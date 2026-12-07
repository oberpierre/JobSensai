# JobSensai &middot; [![Build & Test](https://github.com/oberpierre/JobSensai/actions/workflows/build.yaml/badge.svg)](https://github.com/oberpierre/JobSensai/actions/workflows/build.yaml)

A smart LLM-powered job board that helps you find jobs and optimize your CV to match job descriptions.

## Prerequisites

### Required
- **[Ollama](https://ollama.com/download/)**: Required for the LLM components.
- **[Docker Desktop](https://www.docker.com/products/docker-desktop/)**: Required for database infrastructure (PostgreSQL, Redis) and Devcontainers.

### Manual Setup Only (Not required for Devcontainer)
- **[Bazel](https://bazel.build/install)**:
  - Recommended: Use [Bazelisk](https://github.com/bazelbuild/bazelisk?tab=readme-ov-file#installation) to manage Bazel versions automatically.
  - Refer to [.bazelversion](./.bazelversion) for the exact version to use.
- **[Aspect CLI](https://github.com/aspect-build/aspect-cli/releases)**: Enhances Bazel with better developer experience and plugins.
  - MacOS: `brew install aspect-build/aspect/aspect`

> **Note:** Python and dependencies are managed by Bazel. You do **not** need to manually install Python or manage virtual environments to run the application.

## Development Setup

### Option 1: Devcontainer (Recommended)

This project is configured with a **Dev Container** for VS Code, which provides a pre-configured environment with all necessary tools (Bazel, Python, etc.) installed.

1. Install the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers) in VS Code.
2. Open the project folder in VS Code.
3. Click **"Reopen in Container"** when prompted, or run the command via the Command Palette (`Cmd+Shift+P` -> `Dev Containers: Reopen in Container`).

### Option 2: Manual Setup

1. Install all [Prerequisites](#prerequisites) listed above.
2. Start the infrastructure services (PostgreSQL + Redis):
    ```bash
    docker-compose -f .build/docker-compose.yml up -d
    ```

## Environment Configuration

Before running the application, you need to set up your environment variables:

1. **Copy the example environment file:**
    ```bash
    cp .env.example .env
    ```

2. **Review and adjust the values in `.env` as needed:**
    - **For Devcontainer users:** The default values in `.env.example` are pre-configured for the containerized environment and should work out of the box.
    - **For Manual Setup users:** Update the following settings to connect to your local infrastructure:
        - Uncomment and use `POSTGRES_HOST=localhost` and `POSTGRES_PORT=20001`
        - Uncomment and use `REDIS_HOST=localhost` and `REDIS_PORT=20002`
        - Set `OLLAMA_HOST=localhost` (instead of `host.docker.internal`)

3. **Key configuration sections:**
    - **Database:** PostgreSQL connection settings
    - **Redis:** Cache and task queue connection settings
    - **LLM (Ollama):** Connection to the Ollama service for LLM features
    - **Scraper settings:** Control download delays and concurrent requests

> **Note:** The `.env` file is required for all services to run successfully.

## Managing Dependencies

Python dependencies are managed via `requirements.in`.

1. **Update dependencies:** Edit [`requirements.in`](./requirements.in).
2. **Lock dependencies:** Run the following command to update `requirements_lock.txt`:
    ```bash
    bazel run //:requirements.update
    ```

## Running the Application

### 1. LLM Service
The LLM service handles CV optimization and job analysis.

**Prerequisite:** Ensure Ollama is running (`ollama serve`) and you have pulled the required model.
> **Note:** The default model is `qwen3-coder:30b` (see `llm/model.py`). Set the `OLLAMA_MODEL` environment variable to use a different one.

```bash
ollama pull qwen3-coder:30b # Pull the model(s) you intend to use
```

**Run the service:**
```bash
bazel run //llm:main
```

### 2. Scraper Service
The scraper aggregates job listings from various sources.

**Run the scraper:**
```bash
bazel run //scraper:main
```

**Run the scraper worker:**
```bash
bazel run //scraper:worker
```

**Run the Silver worker**, which turns stored postings into structured job rows:
```bash
bazel run //scraper:silver_worker
```

It loads every adapter and mapping once, when it starts, so restart it after one merges.

### 3. Adapter Learning Worker

The learning worker consumes the two adapter-learning queues from Redis, generates a parsing adapter with the LLM, gates the generated files with the commit hook's own ruff and format checks, runs that artifact's own snapshot test so nothing else in the checkout affects the verdict, and opens a pull request for it. Unlike the services above it writes to your clone and pushes from it, so treat it as an operator task rather than something to leave running unattended.

**Prerequisites:**

- Ollama running with the model pulled, as in section 1.
- An authenticated `gh`. The worker runs `gh auth status` before it consumes anything and exits non-zero with `Cannot publish` when that fails, so a missing credential costs a restart rather than a half-finished run.
- A pushed base branch. The worker runs from your own checkout and publishes against `LEARNING_BASE_BRANCH`, which defaults to `main` and also means `main` when empty. Setting it in `.env` makes every restart inherit it. Each publish fetches that branch, creates the artifact's branch off `origin/<branch>`, commits only the generated files, force-pushes it (replacing an earlier attempt whose PR was never opened), opens the PR against that branch, and returns the checkout to the local branch with nothing staged, so unpushed commits and edits never reach the PR. A discovery or index task publishes on the board's branch, `feature/<kind>-<domain>_v<N>`, and goes on to learn the board's detail artifact in the same task, committing it second on that branch so one PR carries both. The PR is a draft when either gate is red, and also when the detail artifact did not come with it, in which case its body says why and the detail artifact is learned later from Bronze on its own branch. A board published under the earlier `_discovery_v<N>` or `_index_v<N>` branch counts as published.

**Run it:**

```bash
bazel run //llm:worker
```

It reads `.env` for Redis and Ollama exactly as the scraper does, and logs `Starting LLM Worker, listening on [...]` as soon as the `gh` check passes, so the absence of that line points at the credential rather than at Redis. The Redis client connects lazily, which means a wrong host or password surfaces a moment later on the first poll instead of at startup.

At startup, after the `gh` check, it logs a line ending `HEAD vs origin/<branch>: <state>`. `in sync` is the intended state. `ahead N` means push first, because local commits are in the gate's tree but not in the PR's parent. `behind M` means pull first. `ahead N, behind M` means reconcile the two. `unknown` means the fetch failed, so check the branch name and the network.

Never close a PR to get rid of it, because a closed PR counts as published and that board is never learned again. A PR the worker opened against the wrong base, because `LEARNING_BASE_BRANCH` was unset or wrong, means the first publish has already moved the checkout to that base. Stop the worker, check out the intended branch, fix the variable, then run `gh pr edit <number> --base <branch>`. A PR for a board you did not mean to learn is retargeted to `main` with `gh pr edit <number> --base main` and left for review there, since the deployed app enqueues learning tasks to the same Redis.

CI runs only on PRs into `main`, so a PR against another base gets no CI. The reviewer checks out its branch and runs both `bazel test //adapters:adapter_test --test_filter=<the PR's test module>`, once for each test module the PR carries, which is two when the detail artifact came with it, and `bazel test //tools/lint:ruff_test` there before merging, and a `ruff_test` finding that names a file outside the PR is local clutter.

**With a different model:**

```bash
OLLAMA_MODEL=qwen3.8:27b-mlx bazel run //llm:worker
```

`bazel run` hands the binary your shell's environment, and `.env` is loaded without overriding what is already set, so a variable supplied this way wins over the file without editing it. That holds for every knob `.env.example` documents, not just this one.

**Against a remote Redis, keeping the password out of your shell history and out of `.env`:**

```bash
read -rs -p 'Redis password: ' REDIS_PASSWORD && export REDIS_PASSWORD && echo
export REDIS_USERNAME=<acl-user> REDIS_HOST=<host> REDIS_PORT=<port>
bazel run //llm:worker
```

`read -rs` prints nothing as you type, and history records only the `read` line rather than what you typed into it. Writing `REDIS_PASSWORD=... bazel run ...` as one line does the opposite, storing the password in history verbatim. The export lives as long as the shell, so run `unset REDIS_PASSWORD` when you are done with it. This keeps the value off your terminal and out of the file, though it stays readable in the process environment to anyone already on the machine as your user.

**While it runs:** a domain being learned is leased for 30 minutes by default, so a second task for the same board and adapter type is dropped rather than queued behind the first. A model slow enough to outlive that lease learns one domain twice. You may set the lease duration by setting `LEARNING_LEASE_TTL_SECONDS` in `.env` or the shell.

### 4. Database Migrations

`init_db`, run at startup by `scraper/worker.py` and `scraper/silver_worker.py`, applies the chain under `scraper/migrations/versions/` while holding a Postgres advisory lock, so several workloads starting at once serialise instead of racing. Authoring a revision is a separate step, through `scraper/migrations_cli.py`, behind `bazel run //scraper:migrate`.

**Generate a revision after changing a model in `scraper/models.py`:**

```bash
bazel run //scraper:migrate -- revision -m "add company size"
```

This never touches your own database. It builds a scratch one from the migration chain, diffs the models against that, writes the new file into `scraper/migrations/versions/`, and drops the scratch database whether or not the diff found anything. Review what it wrote, then run `aspect format` before committing it: autogenerate's raw output is unwrapped, and the `op.add_column(..., sa.Column(...))` boilerplate alone is enough to push essentially every generated line over this repo's limit, not just an unusual column or table name, which is a formatting gap rather than a broken tool. A **rename is always hand-written**: autogenerate has no notion of a rename, and renders one as a `drop_column` paired with an `add_column`, which loses the column's data rather than carrying it forward the way a real rename would.

**Check that the models and the migration chain still agree:**

```bash
bazel run //scraper:migrate -- check
```

Exits non-zero, naming the column or table it found, when a model changed with no matching revision. Nothing else in the build catches that gap. Both subcommands read `.env` for the same Postgres connection settings the rest of the scraper uses.

**A database created before migrations existed** stops both workers at startup with `DuplicateTable`. Its tables were made by the application's old `create_all`, so `init_db` finds no record of the first revision and tries to create them again. Record that revision as already applied, which is all `alembic stamp` would do, by running this once in `psql` against that database:

```sql
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL,
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);
INSERT INTO alembic_version (version_num) VALUES ('832e44da0602');
```

The next start then applies every later revision. Stamp only a database the application itself created and nobody altered by hand since, because the stamp asserts its schema is exactly the first revision's. With the compose setup above, `docker compose -p jobsensai exec postgres psql -U jobsensai jobsensai` opens that session from the host.

## API boards

A board whose postings come from a JSON API rather than from HTML pages is added on the admin screen (`/admin`) with the type **API**, its start URL being the API's listing endpoint. Such a board is read by two JSON mapping documents in `adapters/adapters/mappings/` instead of Python adapters. The *index* mapping finds the postings in the listing response, and the *detail* mapping turns one posting into a job row, both written as JMESPath expressions. The learning worker learns each mapping and opens a pull request for it, exactly as it does for an adapter. Until the index mapping has merged the spider stores nothing for the board, and until the detail mapping has merged the Silver worker refuses its postings, each enqueueing a learning task instead. Restart the Silver worker after a mapping merges, since it loads mappings only at startup.

The start URL has to ask the API for everything a job row needs. On Greenhouse (`https://boards-api.greenhouse.io/v1/boards/<board>/jobs`) that means `content=true`, without which a posting carries no description, and `pay_transparency=true`, without which it carries no pay range.

**Narrowing a board to some of its postings.** A query parameter whose name starts with `filter.` is never sent to the API. The spider removes it before fetching and then keeps only the postings it matches. The rest of its name is a JMESPath expression read on each posting, and its value is the text that expression's result must equal. A repeated parameter allows any of its values, and an expression yielding a list matches when any element does. So `filter.offices[].id=4063231008&filter.offices[].id=4029282008` keeps the postings listing either office, and the brackets may be stored percent-encoded (`filter.offices%5B%5D.id`). A filter that is not valid JMESPath, or that resolves on no posting at all, refuses the whole response and logs `filter.<expression> is invalid` or `did not resolve on any posting`, since either one is a mistake in the URL. Filters read the postings carried in the listing response itself, as Greenhouse's are, so they have no effect on an API whose listing carries only links.

## Running it locally

The API and the built web frontend ship in one image, `jobsensai-web`, containing `//api:server` with the `//web:dist` build mounted as its SPA. Build and load it into the local Docker daemon:

```bash
bazel build //oci:web_image
bazel run //oci:web_load
```

The API only queries tables and never creates them. `init_db` lives in `scraper/worker.py` and `scraper/silver_worker.py`, so pointed at a Postgres that has never run either, it answers `500` with `relation "start_urls" does not exist`. Run the worker once against that Postgres first and stop it once it logs "Worker started", which it does after `init_db` and therefore after the tables exist:

```bash
bazel run //scraper:worker
```

That reads `.env` for its host, so it reaches whichever Postgres the setup above configured. Manual-setup readers need `docker-compose -f .build/docker-compose.yml up -d` running first, whereas the devcontainer already composes it.

Then run the image against that same Postgres:

```bash
docker run --rm -p 8000:8000 \
  -e POSTGRES_HOST=host.docker.internal \
  -e POSTGRES_PORT=20001 \
  jobsensai-web:latest
```

Open `http://localhost:8000`: the API answers under `/api`, and every other path serves the SPA. The image carries no `.env`, so any credential that is not the default in `.env.example` (`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`) has to be passed as its own `-e` flag.

This devcontainer and Apple Silicon are both arm64, while the image is built for linux/amd64, so build and run it there only to inspect the image, not to serve traffic.

## Releasing

Pushing a tag matching `v*` is what deploys. Merging to `main` builds, tests and publishes the four images but does not deploy them, so nothing reaches the cluster until someone tags. The tag may sit on any branch, so a branch can be released before it merges.

One release run, in order: builds and tests everything, smoke-tests the four images, publishes them as `sha-<short>` and as the tag itself, deploys, then opens the GitHub release whose notes GitHub generates from the pull requests merged since the previous release.

```bash
git tag v1.2.0
git push origin v1.2.0
```

A tag whose name contains a hyphen, such as `v1.2.0-rc.1`, is published as a prerelease.

A failed deploy leaves the tag and the images in place with no release. Re-running the workflow from the Actions tab is the repair.

A published tag is cut once and never moved. The deployed image is named by the tag itself, so force-pushing a tag onto a different commit rebuilds and overwrites its images while the workload's image reference stays the same string, and a cluster that sees no change in that string keeps running what it already pulled. Cut a new version instead.

Keep the tag to `v`, digits and dots, with an optional hyphenated prerelease suffix. It becomes an image tag verbatim, so a character a registry rejects, `+` among them, fails the run only after the whole build and smoke-test suite has already passed.

## Code Quality

We enforce code quality using **Ruff** for both formatting and linting, integrated via Bazel with [aspect_rules_lint](https://github.com/aspect-build/rules_lint). This approach provides incremental, cacheable builds and hermetic test environments.

### Configuration
- **`.ruff.toml`**: Central Ruff configuration
- **`tools/lint/linters.bzl`**: Defines the aspect rules and test macro for linters
- **`tools/lint/BUILD.bazel`**: Instantiates lint tests for specific targets
- **`tools/format/BUILD.bazel`**: Defines the aspect rules and test macros for formatters

### Commands

**Formatting:**
```bash
aspect format             # Auto-format all files in workspace
bazel run format          # Auto-format all files in workspace
bazel run format.check    # Check formatting without modifying files
aspect test format_tests  # Run formatting checks as tests (CI-friendly)
```

**Linting with Aspect CLI (Recommended):**
```bash
aspect lint                   # Lint all targets recursively
aspect lint //llm:main        # Lint specific target
aspect lint --fix //llm:main  # Auto-fix linting issues where possible
```

**Linting as Bazel Tests:**
```bash
aspect test lint_tests        # Run all lint tests defined in root BUILD.bazel
aspect test //tools/lint/...  # Run all lint tests in tools/lint
```

### Git Hooks

The repository ships hooks in `.githooks/`. Git does not pick up a hooks directory on its own, so each clone points itself at this one once:

```bash
git config core.hooksPath .githooks
```

`pre-commit` formats and lints only what the commit touches: a formatting check over every staged file Prettier or Ruff knows how to format, `ruff check` over every staged Python file, and, whenever a `BUILD.bazel` is staged, a check that no Python target has been left out of `//tools/lint:ruff_test`. It does not run tests, because a hook slow enough to be worth bypassing stops being a hook.

`commit-msg` checks the message the commit is about to record.

### Adding Linting to New Targets

When you create new targets, add them to the corresponding linting suite:

1. **Add target to the appropriate lint test** in `tools/lint/BUILD.bazel`:
   ```bazel
   ruff_test(
       name = "ruff_test",
       srcs = [
           "//llm:main",
           "//your_new_package:target",  # Add here (for a target to be linted with ruff in this example)
       ],
   )
   ```

2. When creating a new test suite, ensure you extend the `lint_tests` suite in root `BUILD.bazel`
   ```bazel
    test_suite(
        name = "lint_tests",
        tests = [
            "//tools/lint:ruff_test",
            "//tools/lint:your_new_lint_test",  # Add here
        ],
    )
   ```

> **Important:** Lint tests use Bazel aspects and require explicit target references, which means they do **not** support glob patterns like `//...`. Always update `srcs` when adding new code to ensure comprehensive linting or use `aspect lint` instead.

## License

Licensed under the Business Source License 1.1. See [LICENSE](LICENSE) for details.

For commercial licensing inquiries, please contact the project maintainer.

