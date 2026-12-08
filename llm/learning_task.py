"""The lifecycle of one adapter- or mapping-learning task, from queue message to PR."""

import json
import logging
from urllib.parse import urlsplit

from llm import adapter_files
from llm.adapter_files import (
    AdapterNames,
    MappingNames,
    _adapter_names,
    _mapping_names,
    board_basename,
    staged_paths,
)
from llm.board_rechain import BoardRechain
from llm.detail_chain import DetailChain
from llm.learning_errors import TruthAgentUnreadable, UnlearnablePage
from llm.mapping_learning import (
    company_note,
    content_url_note,
    learn_mapping,
    paging_note,
)
from llm.mapping_task import DroppedTask, read_mapping_task
from llm.model import LLMModel, extraction_num_ctx, index_num_ctx
from llm.overlay_learning import learn_overlay, move_literal_company
from llm.paging_probe import probe_next_page
from publisher.publisher import FollowOn

logger = logging.getLogger(__name__)


class LearningTaskRunner(DetailChain, BoardRechain):
    """Runs one learning task against the Redis client, publisher, lease methods,
    per-type learning flows and llm_url its host provides.
    """

    def _chain_detail(
        self, domain: str, url: str, index_names: MappingNames, index_body: object
    ) -> tuple[FollowOn | None, str]:
        def learn(raw: str, source: str, _rendered: bool) -> FollowOn:
            model = LLMModel(base_url=self.llm_url, num_ctx=extraction_num_ctx())
            names, _ = learn_mapping(model, domain, source, json.loads(raw), "detail")
            moved = move_literal_company(names, domain, source)
            paths = staged_paths(names.basename, "mapping")
            passed, output = self._run_adapter_tests(paths)
            notes = company_note(names)
            if moved is not None:
                overlay_paths = staged_paths(moved[0].basename, "mapping")
                overlay_passed, overlay_output = self._run_adapter_tests(overlay_paths)
                paths = [*paths, *overlay_paths]
                passed = passed and overlay_passed
                output = f"{output}\n{overlay_output}"
                notes = moved[1]
            return FollowOn(
                adapter_type="detail",
                kind="mapping",
                paths=paths,
                passed=passed,
                test_output=output,
                notes=notes,
            )

        return self._chain(
            domain,
            url,
            adapter_files._mapping_path(index_names),
            "detail mapping",
            lambda raw: json.loads(raw) == index_body,
            learn,
        )

    def _chain_extraction(
        self, domain: str, url: str, index_names: AdapterNames, index_html: str
    ) -> tuple[FollowOn | None, str]:
        def learn(raw: str, source: str, rendered: bool) -> FollowOn:
            names, _ = self._learn_extraction(domain, source, raw, rendered=rendered)
            paths = staged_paths(names.basename, "adapter")
            passed, output = self._run_adapter_tests(paths)
            return FollowOn(
                adapter_type="extraction",
                kind="adapter",
                paths=paths,
                passed=passed,
                test_output=output,
            )

        return self._chain(
            domain,
            url,
            adapter_files._adapter_path(index_names),
            "extraction adapter",
            lambda raw: raw.strip() == index_html.strip(),
            learn,
            retry_rendered=True,
        )

    def _learn_extraction_rendered(
        self, domain: str, url: str
    ) -> tuple[AdapterNames, str]:
        """Learn from the task's own page fetched once through the browser."""
        try:
            page = self._fetch_page(url)
        except Exception as exc:
            raise UnlearnablePage(f"the rendered fetch failed: {exc}") from exc
        return self._learn_extraction(domain, url, page, rendered=True)

    def process_task(self, message: bytes, queue_name: str) -> bool:
        """Route a learning task to the generation flow for its artifact and type.

        Returns True when the task was pushed back onto its queue rather than acted
        on, so the caller can back off instead of hammering the queue.
        """
        # Resolved up-front so the learning lock is namespaced by it and stays
        # reachable for cleanup in the except blocks below, on every path.
        adapter_type = "discovery" if "discovery" in queue_name else "extraction"
        # One binding feeds both the already-published check and the publish that
        # follows it, so the two branch names cannot drift apart.
        kind = "adapter"
        mapping_type: str | None = None
        # mapping_type on the mapping path, adapter_type otherwise: every lease
        # site reads this one binding rather than picking its own.
        lease_type = adapter_type
        domain: str | None = None
        # The company an overlay task is learned for, which leases and names it
        # where a mapping task uses the host.
        overlay_key: str | None = None
        lock_key: str | None = None
        # Bound early like domain and lock_key: the UnlearnablePage except clause
        # below reads it, and it must exist even if the try raises before the
        # line that would otherwise assign it.
        url: str | None = None

        try:
            task = json.loads(message)
            document: dict | list | None = None
            raw_html: str | None = None

            if "artifact" in task:
                read = read_mapping_task(task, queue_name)
                if isinstance(read, DroppedTask):
                    logger.error(*read.log_args)
                    return False
                domain, url = read.domain, read.url
                document, mapping_type = read.document, read.mapping_type
                overlay_key = read.overlay_key

                kind = "mapping"
                lease_type = mapping_type
                if overlay_key:
                    lease_type = "overlay"
            else:
                domain = task.get("domain") or None
                if not domain:
                    url = task.get("url", "")
                    domain = urlsplit(url).netloc or None
                if not domain:
                    logger.error("Task has no resolvable domain: %s", task)
                    return False

                raw_html = (
                    task.get("html")
                    or task.get("html_content")
                    or task.get("raw_html")
                    or "<html><body>No HTML provided</body></html>"
                )
                url = task.get("url") or f"https://{domain}"
                lease_type = adapter_type

            if overlay_key:
                domain = overlay_key
            lock_key = f"LEARNING_IN_PROGRESS:{lease_type}:{domain}"
            logger.info("Processing %s task for domain: %s", lease_type, domain)

            if not self.start_learning(domain, lease_type):
                logger.info("Learning already in progress for domain: %s", domain)
                return False

            # The lease only dedups tasks racing in one scrape run. Across runs the
            # board still has no adapter until its PR merges and the scraper redeploys,
            # so every crawl re-enqueues, because GitHub is what knows the work
            # is already done.
            names = (
                _mapping_names(domain, "overlay" if overlay_key else mapping_type)
                if kind == "mapping"
                else _adapter_names(domain, adapter_type)
            )
            # A discovery task's branch is the board's, with its own artifact's
            # earlier branch also counting. A detail task keeps its own branch, and
            # the board's counts only when its PR carries this detail artifact.
            board = board_basename(domain)
            is_index = lease_type in ("discovery", "index")
            branch_basename = board if is_index else names.basename
            if is_index:
                pr_state = self.publisher.has_existing_pr(
                    branch_basename, kind=kind, also=(names.basename,)
                )
            elif overlay_key:
                pr_state = self.publisher.has_existing_pr(branch_basename, kind=kind)
            else:
                pr_state = self.publisher.has_existing_pr(
                    branch_basename,
                    kind=kind,
                    board=(board, staged_paths(names.basename, kind)[0]),
                )
            if pr_state is None:
                # Undeterminable is not "already published": the task would be lost
                # for good, so it goes back on the queue instead of being dropped.
                logger.error(
                    "Could not determine PR state for %s, returning task to %s",
                    names.basename,
                    queue_name,
                )
                if not self.publisher.can_publish():
                    # A credential revoked mid-run would otherwise requeue every
                    # later task forever with no further check.
                    logger.error("Cannot publish: run `gh auth login` and restart")
                    self.running = False
                    self._publish_unavailable = True
                # Release before requeueing: lpush-then-release reopens the window a
                # second consumer could pop the message through before the lease clears.
                self.release_learning(domain, lease_type)
                self.redis_client.lpush(queue_name, message)
                return True
            if pr_state is True:
                logger.info("Adapter %s already has a PR, skipping", names.basename)
                if is_index:
                    self._rechain(domain, url, names, kind, document, raw_html)
                self.release_learning(domain, lease_type)
                return False

            if overlay_key:
                model = LLMModel(base_url=self.llm_url, num_ctx=extraction_num_ctx())
                names, model_name = learn_overlay(
                    model, task["extends"], overlay_key, url, document
                )
            elif kind == "mapping":
                num_ctx = (
                    index_num_ctx() if mapping_type == "index" else extraction_num_ctx()
                )
                model = LLMModel(base_url=self.llm_url, num_ctx=num_ctx)
                names, model_name = learn_mapping(
                    model, domain, url, document, mapping_type
                )
            elif adapter_type == "discovery":
                names, model_name = self._learn_discovery(domain, url, raw_html)
            else:
                try:
                    names, model_name = self._learn_extraction(domain, url, raw_html)
                except UnlearnablePage:
                    names, model_name = self._learn_extraction_rendered(domain, url)
            resolved_type = mapping_type if kind == "mapping" else adapter_type
            if overlay_key:
                resolved_type = "overlay"
            probe_note = ""
            if mapping_type == "index":
                probe_note = probe_next_page(names, url, self._sample_postings)

            # Before the gate, so the host mapping is tested as it is committed.
            moved = (
                move_literal_company(names, domain, url)
                if mapping_type == "detail" and not overlay_key
                else None
            )
            staged = staged_paths(names.basename, kind)
            passed, test_output = self._run_adapter_tests(staged)
            logger.info(
                "%s %s for %s: gate %s",
                resolved_type,
                kind,
                domain,
                "passed" if passed else "FAILED (left for review)",
            )

            notes = ""
            if mapping_type == "detail":
                notes = company_note(names)
            elif mapping_type == "index":
                notes = " ".join(
                    note
                    for note in (
                        content_url_note(names),
                        paging_note(names),
                        probe_note,
                    )
                    if note
                )
            then: list[FollowOn] = []
            if moved is not None:
                overlay_paths = staged_paths(moved[0].basename, "mapping")
                overlay_passed, overlay_output = self._run_adapter_tests(overlay_paths)
                notes = moved[1]
                then.append(
                    FollowOn(
                        adapter_type="overlay",
                        kind="mapping",
                        paths=overlay_paths,
                        passed=overlay_passed,
                        test_output=overlay_output,
                    )
                )
            follow_on: FollowOn | None = None
            unchained = ""
            if is_index:
                if mapping_type == "index":
                    follow_on, unchained = self._chain_detail(
                        domain, url, names, document
                    )
                else:
                    follow_on, unchained = self._chain_extraction(
                        domain, url, names, raw_html or ""
                    )
                if follow_on is not None:
                    then.append(follow_on)
            # Red runs publish too as a draft PR carrying the failure for manual fixing.
            pr_url = self.publisher.publish(
                basename=branch_basename,
                domain=domain,
                adapter_type=resolved_type,
                passed=passed,
                test_output=test_output,
                model_name=model_name,
                paths=staged,
                kind=kind,
                notes=notes,
                then=then,
                **({"unchained": unchained} if unchained else {}),
            )
            if pr_url:
                logger.info("Opened PR for %s: %s", names.basename, pr_url)
            else:
                # No PR exists, so the next crawl's gh check finds nothing and retries.
                logger.error(
                    "Publish failed for %s. Retrying with next crawl.", names.basename
                )
            self.release_learning(domain, lease_type)
            return False

        except TruthAgentUnreadable as exc:
            # Unlike UnlearnablePage, the same page may well yield a readable answer
            # next time, since a truncated or wrongly-shaped generation is what the
            # loop already requeues elsewhere for an undeterminable has_existing_pr.
            if kind == "mapping":
                logger.error(
                    "Truth agent reply unreadable for domain=%s url=%s artifact=%s"
                    " mapping_type=%s: %s",
                    domain,
                    url,
                    kind,
                    mapping_type,
                    exc,
                )
            else:
                logger.error(
                    "Truth agent reply unreadable for domain=%s url=%s"
                    " adapter_type=%s: %s",
                    domain,
                    url,
                    adapter_type,
                    exc,
                )
            self.release_learning(domain, lease_type)
            self.redis_client.lpush(queue_name, message)
            return True

        except UnlearnablePage as exc:
            # Dropped rather than requeued: the same page yields the same answer, so
            # a requeue only spins, and the next crawl re-enqueues the board anyway.
            if kind == "mapping":
                logger.error(
                    "Learned nothing for domain=%s url=%s artifact=%s"
                    " mapping_type=%s: %s",
                    domain,
                    url,
                    kind,
                    mapping_type,
                    exc,
                )
            else:
                logger.error(
                    "Learned nothing for domain=%s url=%s adapter_type=%s: %s",
                    domain,
                    url,
                    adapter_type,
                    exc,
                )
            # Held to its TTL rather than released: this path opens no PR, so nothing
            # else stops every other queued task for this board from each running a
            # full truth-agent call before being dropped the same way.
            return False
        except json.JSONDecodeError as exc:
            logger.error("Failed to decode task message: %s", exc)
            return False
        except Exception as exc:
            logger.error("Unexpected error processing task: %s", exc, exc_info=True)
            if lock_key:
                self.redis_client.delete(lock_key)
            return False
