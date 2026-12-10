[![Automated Tests](https://github.com/natelandau/nd/actions/workflows/automated-tests.yml/badge.svg)](https://github.com/natelandau/nd/actions/workflows/automated-tests.yml) [![codecov](https://codecov.io/gh/natelandau/nd/graph/badge.svg?token=HpyhUwExqh)](https://codecov.io/gh/natelandau/nd)

# nd

A friendly command-line tool for managing a Nomad cluster.

`nd` wraps the Nomad HTTP API and the local `nomad` binary in a small set of
task-focused commands. The commands connect the job, volume, and variable files on your
disk to the live cluster. You refer to jobs and volumes by name, and `nd` finds the
allocation ID and task name for you.

## Features

- A one-screen cluster dashboard covering nodes, jobs, allocations, deployments,
  evaluations, and host volumes.
- Deploy and stop commands that watch the rollout or drain live and report a clear
  success or failure at the end.
- Job-file aware commands that discover and work with your local `.hcl` and `.nomad` specs
- Interactive shell and log streaming for any task, with a prompt to pick the job,
  allocation, and task when the choice is ambiguous.
- Dynamic host volume management: register, delete, and list host volumes across
  every eligible node.
- Nomad variable management: compare variable files with the cluster, read, set,
  and delete variables, and push files when you choose. Values never appear in
  tables or error messages.
- Standard `NOMAD_*` environment variables work by default, with an optional
  config file for settings you do not want to retype.

## Requirements

- Python 3.13, 3.14, or 3.15.
- A reachable Nomad cluster.
- The `nomad` binary on your `PATH`. The `plan`, `run`, `update`, and `exec` commands
  shell out to it, because the HTTP API cannot parse HCL2 job files and does
  not own the interactive exec protocol. The other commands use the API only.

## Installation

The tool is published to PyPI as `nomadctl`. The installed command is `nd`.

Install it as an isolated CLI with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install nomadctl
```

Or with `pipx`:

```bash
pipx install nomadctl
```

Confirm the install:

```bash
nd --version
```

## Configuration

`nd` reads each setting from three places. When a setting appears in more than one
place, the source higher in this list wins:

1. Environment variables (`NOMAD_*`)
2. The `[nomad]` table of the config file
3. Built-in defaults

If you already run `nomad` from your shell, `nd` targets the same cluster with no
extra setup. An empty environment variable counts as not set.

### Settings

| Environment variable    | Config key        | Purpose                      | Default                    |
| ----------------------- | ----------------- | ---------------------------- | -------------------------- |
| `NOMAD_ADDR`            | `address`         | Cluster API address          | `http://127.0.0.1:4646`    |
| `NOMAD_TOKEN`           | `token`           | ACL token                    | none                       |
| `NOMAD_NAMESPACE`       | `namespace`       | Default namespace            | none                       |
| `NOMAD_REGION`          | `region`          | Default region               | none                       |
| `NOMAD_CACERT`          | `ca_cert`         | Path to a CA certificate     | none                       |
| `NOMAD_CLIENT_CERT`     | `client_cert`     | Path to a client certificate | none                       |
| `NOMAD_CLIENT_KEY`      | `client_key`      | Path to a client key         | none                       |
| `NOMAD_TLS_SERVER_NAME` | `tls_server_name` | TLS server name override     | none                       |
| `NOMAD_UI_URL`          | `ui_url`          | Base URL for web UI links    | falls back to `NOMAD_ADDR` |
| none                    | `timeout`         | API request timeout, seconds | `60`                       |

### Config file

For settings you do not want to export every session, create
`~/.config/nd/config.toml` (or `$XDG_CONFIG_HOME/nd/config.toml`). An environment
variable overrides the same setting in this file.

```toml
[nomad]
address = "https://nomad.example.com:4646"
token   = "your-acl-token"
ui_url  = "https://nomad.example.com"

# Directories nd searches for .hcl and .nomad job files.
[jobs]
directories = ["~/homelab/jobs"]

# Directories nd searches for host volume spec files.
[volumes]
directories = ["~/homelab/volumes"]

# Directories nd searches for variable spec files (*.nv.hcl and *.nv.json).
[variables]
directories = ["~/homelab/variables"]
```

The `[jobs]`, `[volumes]`, and `[variables]` directory lists power the file-aware
commands. Without them, `list`, `plan`, `run`, `update`, and the `volume` and `var`
commands have nothing to discover.

## Quick start

Point `nd` at your cluster, then look at it:

```bash
export NOMAD_ADDR="https://nomad.example.com:4646"
export NOMAD_TOKEN="your-acl-token"

nd
```

Add a job directory to your config file, then list your specs against the live
cluster:

```bash
nd list
```

Deploy a job that is not yet running and watch it roll out:

```bash
nd run web
```

Follow its logs, then open a shell inside it:

```bash
nd logs web
nd exec web                    # open a shell inside it
nd exec web -- ps -ef          # or run a single command
nd exec web -T -- env          # -T skips the pseudo-terminal, so lines end in LF, not CRLF
```

## Commands

Run `nd --help`, or `nd <command> --help`, for the full option list at any time.

| Command                     | What it does                                                                      |
| --------------------------- | --------------------------------------------------------------------------------- |
| `nd status`                 | Show a cluster overview. Also runs for `nd` alone, with any of its options.       |
| `nd status --hosts`         | Pivot the same overview to one panel per machine, with its server role and jobs.  |
| `nd status --usage`         | Show live CPU and memory use per machine and task. Add `--watch` to refresh it.   |
| `nd status NAME`            | Show a job's URLs, ports, tasks, CPU and memory use, and recent logs.             |
| `nd doctor [NAME]`          | List job and cluster problems, worst first. Exits 1 on any warning.               |
| `nd list`                   | List discovered job files and whether each is running, dead, or not deployed.     |
| `nd plan [JOB]`             | Preview the changes one or more job files would apply, including to running jobs. |
| `nd run [JOB]`              | Deploy not-yet-running job files and watch the rollout.                           |
| `nd update [JOB]`           | Recreate a running job from its local file and watch the rollout.                 |
| `nd stop [JOB]`             | Stop, and optionally purge, running jobs and watch them drain.                    |
| `nd logs [JOB]`             | Stream, tail, or export a task's logs, or all of a job's tasks at once.           |
| `nd exec [JOB] [-- CMD]`    | Open a shell inside a running task, or run one command in it.                     |
| `nd signal [JOB] -s SIG`    | Send a signal to a running task, such as to trigger an on-demand action.          |
| `nd restart [JOB]`          | Restart a running allocation's tasks, or one task, in place.                      |
| `nd clean`                  | Force garbage collection and reconcile job summaries.                             |
| `nd volume register [NAME]` | Register host volumes on every eligible node.                                     |
| `nd volume delete [NAME]`   | Delete registered host volumes matching the selected specs.                       |
| `nd volume list [NAME]`     | List host volume specs and where each is registered.                              |
| `nd var list [NAME]`        | Compare cluster variables with spec files. Shows key names, never values.         |
| `nd var get NAME [KEY]`     | Read a variable, values included. With `KEY`, print only that value.              |
| `nd var set PATH KEY=VALUE` | Set keys in a variable and keep its other keys. Creates the variable if needed.   |
| `nd var unset NAME KEY`     | Remove keys from a variable.                                                      |
| `nd var delete [NAME]`      | Delete variables from the cluster, after a confirmation.                          |
| `nd var push [NAME]`        | Write spec file variables to the cluster.                                         |

### Targeting jobs by name

Commands that take a `JOB` or `NAME` argument match by case-insensitive substring:
any name that contains the text matches, so `web` finds both `web` and `reverse-web`.
A single match runs immediately. Several matches open a prompt. Omit the argument
to pick from a list of every candidate.

```bash
nd run web          # runs the job whose name contains "web" (prompts if several match)
nd stop             # prompts you to choose from all running jobs
```

`nd doctor`, `nd volume list`, and `nd status NAME --json` never prompt. They show every
match. Without a name, `nd status` shows the cluster overview.

### Job details

`nd status NAME` shows one panel for each selected job, with a section for each
current allocation. If your terminal supports links, you can click each URL and address.

```bash
nd status web            # URLs, ports, tasks, and the last 5 lines of each log
nd status web --tail 20  # the last 20 lines of each log
nd status web --tail 0   # no logs
```

Logs show for each running or failed task, with separate blocks for stdout and stderr.
`--tail` needs a job name, and you cannot combine it with `--json`.

A URL comes from a `Host(...)` rule in the Traefik tags of a service that is registered
with Nomad. `--hosts`, `--usage`, and `--watch` show the whole cluster, so they do not
accept a name.

### Scrolling live views

`nd status --usage --watch` fills the terminal. The progress panel of `nd run`,
`nd update`, and `nd stop` fills the terminal only if the panel is too tall to fit.
Use these keys to scroll a view that fills the terminal:

| Key                             | Moves to                  |
| ------------------------------- | ------------------------- |
| Up and Down, or `k` and `j`     | The previous or next line |
| PgUp and PgDn, or `b` and Space | The previous or next page |
| Home and End, or `g` and `G`    | The top or the end        |

When the view ends, `nd` prints the full view in your terminal. Ctrl-C ends the view,
but `nd update` first [starts its stopped jobs again](#updating-jobs).

### Previewing before you act

Lifecycle commands accept `--dry-run` (`-n`) to report their targets without
touching the cluster:

```bash
nd run --dry-run
nd update web --dry-run
nd stop web --dry-run
nd signal web -s SIGHUP --dry-run
nd restart web --dry-run
nd volume register --dry-run
```

For `nd run` and `nd update`, a dry run still validates each job file locally, so it
catches a broken spec without registering anything.

### Deploying jobs

`nd run` only offers jobs that are not already running. Each selected file is
validated and registered, then watched live until its deployment or allocations
settle. Use `--detach` to register and return without watching the rollout.

If a deployment fails, `nd run` shows why. For each failed allocation, it prints the
recent task events, such as a driver failure or a failed health check, and the last
lines that each failed task wrote to stderr.

If a selected job is still present in the cluster as a dead job (stopped without
`--purge`), `nd run` offers to garbage-collect it first so the new version deploys
onto a clean slate rather than on top of stale deployment history. Pass `--clean`
(`-c`) to purge it without prompting. A non-interactive run leaves the dead job in
place and deploys on top.

```bash
nd run                # choose from every deployable job
nd run web            # deploy the job whose name contains "web"
nd run web --detach   # register and return immediately
nd run web --clean    # purge a leftover dead "web" first, then deploy
```

### Updating jobs

`nd update` recreates a job that is already running. Reach for it to roll out an
edited job file, or to pull a fresh version when the file is unchanged, such as a
container that tracks a moving tag. It only offers jobs that are both running and
have a local file.

Each selected job is stopped, drained, purged, then re-registered from its local
file and watched until the new rollout settles. If the new rollout fails, `nd update`
shows why, the same as `nd run`. The job is fully recreated, so
expect brief downtime. `nd update` confirms before it acts unless you pass `--force`
(`-f`). It purges the job by default, while `nd stop` purges only with `--purge`.
Pass `--no-purge` to keep the job's version history.

If you press Ctrl-C during an update, `nd` starts the stopped jobs again before it quits:

- A job that is not stopped yet continues to run the old version.
- A stopped job drains, and then `nd` registers it again. If the drain fails or takes more
  than two minutes, `nd` does not register the job, and reports it.
- A registered job continues its rollout, but `nd` does not watch it.

The command then exits with code 130.

> **CAUTION:** Do not press Ctrl-C a second time unless you must quit immediately. A
> stopped job can stay down. `nd` prints the `nd run` command for each such job.

```bash
nd update                 # choose from every running job that has a local file
nd update web             # recreate the job whose name contains "web"
nd update web --no-purge  # recreate but keep the version history
nd update web --force     # skip the confirmation prompt
```

Whether a new container image is actually pulled depends on the job's Docker driver
config, such as `force_pull` or a pinned digest, not on `nd`. The recreate
guarantees fresh allocations. The image policy stays with your job spec.

### Working with logs

`nd logs` prints the whole log of one task, then streams stdout and stderr. The stream
stops when the task stops, or when you press Ctrl-C. Output is colored, and lines from
stderr carry a marker. Use flags to select a stream, print a fixed number of
lines, or save the logs:

```bash
nd logs web                   # follow stdout and stderr
nd logs web --stderr          # follow stderr only
nd logs web --tail 100        # print the last 100 lines, no follow
nd logs web --export run.log  # write the current logs to a file
```

Three flags filter the lines. Each flag takes a Python regular expression and accepts
repeats. A pattern that does not compile is a usage error.

```bash
nd logs web --include "ERROR|WARN"    # print only lines that match
nd logs web --exclude "healthcheck"   # hide lines that match, even if they match --include
nd logs web --highlight "timeout"     # print every line and mark each match
```

The filters apply to followed and tailed output. The `--export` file applies
`--include` and `--exclude`, and holds plain text with no color or stderr marker.
Combine `--export` with `--tail` to save only the last lines.

To read every allocation and every task of a job in one stream, add `--all`. The
command does not ask for an allocation or a task. Each line starts with a colored
prefix that names the task and the allocation, for example `app[3f2a1b9c]`. If the
job has more than one task group, the prefix also names the group: `web/app[3f2a1b9c]`.

```bash
nd logs web --all               # follow every task of every allocation
nd logs web --all --task app    # follow only the app task, in every allocation
nd logs web --all --tail 50     # print the last 50 lines of each task, no follow
```

The merged view does these things:

- Each running task prints its last 20 lines, then new output as it arrives.
- The last lines of the three newest failed allocations print once, under a `failed` line.
- When Nomad places or stops an allocation, a dim line says so, and the view adds or removes its tasks.
- The view continues until you press Ctrl-C, also when no allocation is live. If the job is purged, the view stops.

The stream and filter flags work with `--all`. The `--export` flag does not.

### Signaling a task

Some services expose an out-of-band trigger over a POSIX signal. `nd signal` finds the
running task and delivers one, picking the job, allocation, and task the same way
`nd exec` does:

```bash
nd signal ezbak -s SIGUSR1      # ask a scheduled backup to run now
nd signal ezbak -s usr1         # same thing; the name is case-insensitive
nd signal -s SIGHUP             # pick the job from a list
nd signal web -s SIGHUP -t api  # signal the "api" task, skipping the task prompt
nd signal web -s SIGHUP -n      # show the target without sending anything
```

A success line means Nomad delivered the signal to the task. Whether the process acted
on it is up to the process: it can be busy, or it can ignore that signal. Check
with `nd logs ezbak`.

If a job has more than one running allocation, `nd signal` asks which one to signal.
A script or cron job cannot answer that prompt, so the command exits with an error.
Use `--all-allocs` to signal the task in every running allocation. Use `--alloc` to
pick one allocation by the start of its ID:

```bash
nd signal web -s SIGHUP -t api --all-allocs  # signal "api" in every allocation
nd signal web -s SIGHUP --alloc 3f9a         # signal the allocation whose ID starts with 3f9a
```

Allocation IDs change on each deploy. For a script that runs on a schedule, use
`--all-allocs`.

The name is checked against the fixed set Nomad's task drivers accept, which is not the
same as your machine's signal list: `SIGCHLD` and `SIGURG` are refused even though your
libc has them, and `SIGNULL` and `SIGIOT` are accepted even when your libc lacks them. A name
outside that set is rejected before anything is sent, and the error lists the ones you
can use.

Signaling needs the `alloc-lifecycle` capability on the namespace. A token that works
for every other `nd` command can still be refused here, so a "not authorized" error is
worth checking against your ACL policy before you suspect the token itself.

### Restarting a task

`nd restart` restarts tasks in place, on the same node and in the same allocation.
Use it when a process hangs or must read its config again. It is faster than
`nd update` because Nomad does not schedule a new allocation. The job, allocation,
and task are selected the same way as for `nd signal`, but `nd restart` has no
`--alloc` or `--all-allocs` option.

```bash
nd restart web               # restart every running task in the allocation
nd restart web -t api        # restart only the "api" task
nd restart web --all-tasks   # also run prestart and poststart tasks again
nd restart web -n            # show the target without restarting anything
```

By default, Nomad restarts only the tasks that are running. A prestart or poststart
task that finished does not run again unless you add `--all-tasks` (`-a`). You cannot
use `--all-tasks` together with `--task`.

A success line means that Nomad accepted the restart. To see the task start again,
use `nd status` or `nd logs web`. Like signaling, restarting needs the
`alloc-lifecycle` capability on the namespace.

### Stopping jobs

`nd stop` confirms before it acts unless you pass `--force`. Use `--purge` to
garbage-collect the job afterward, `--detach` to return without watching the drain,
and `--no-shutdown-delay` to skip the configured shutdown delays for an immediate
teardown.

```bash
nd stop web                       # confirm, stop, and watch it drain
nd stop web --purge --force       # purge without a prompt
nd stop web --detach              # request the stop and return immediately
```

### Managing host volumes

`nd volume register` and `nd volume delete` create and remove dynamic host volumes
from your local spec files, and `nd volume list` shows where each spec is registered.
Deleting a host volume is irreversible and orphans data for any job that mounts it,
so `nd volume delete` confirms before it acts unless you pass `--force` (`-f`). A
`--dry-run` (`-n`) lists the registrations to delete, with no prompt.

```bash
nd volume register data            # register the "data" volume on eligible nodes
nd volume delete data              # confirm, then delete the "data" registrations
nd volume delete data --force      # delete without a prompt
nd volume delete data --dry-run    # preview what would be deleted
```

### Managing variables

`nd var` compares [Nomad variables](https://developer.hashicorp.com/nomad/docs/concepts/variables)
with spec files, and reads, sets, pushes, and deletes them. A spec file names a
variable path and its items. nd finds spec files in the `[variables]` directories
of your config file. A file ending in `.nv.hcl` uses HCL, and a file ending in
`.nv.json` uses JSON.

```hcl
# web.nv.hcl
path      = "nomad/jobs/web"
namespace = "default"

items {
  api_key = "s3cret"
  db_host = "db.example.com"
}
```

```json
{
  "path": "nomad/jobs/web",
  "namespace": "default",
  "items": { "api_key": "s3cret", "db_host": "db.example.com" }
}
```

The `path` can use letters, digits, `-`, `_`, `~`, and `/`, up to 128 characters.
The `namespace` can use letters, digits, and `-`, up to 128 characters. Every item
value must be a string. A file without `namespace` writes to `default`. The
environment, the config file, and `--namespace` never change the namespace a file
writes to. In a `.nv.json` file, the field names `path`, `namespace`, and `items`
match in any case. nd skips a file that has a problem and prints a warning. The
warning names the file and the reason, never a value.

nd reads each value as `nomad var put` stores it from the same file. A heredoc keeps
its text as written. In a `<<-` heredoc, nd removes the indentation of the closing
marker from each line, but only if every line starts with that indentation. If one
line does not, nd keeps every line as written.

nd skips a `.nv.hcl` file with a warning if it cannot read a value exactly. This
occurs for a template expression such as `${file:/path}`, for a backslash inside
`${...}`, and for a heredoc that contains `${` or `%{`. Use the `.nv.json` form for
values that contain template syntax, such as `${...}` or `%{...}`.

`nd var list` shows each variable with one of five states:

| State        | Meaning                                                           |
| ------------ | ----------------------------------------------------------------- |
| `in sync`    | The cluster variable has the same keys and values as its file.    |
| `differs`    | The cluster variable and its file have different keys or values.  |
| `not pushed` | A spec file exists, but the variable is not in the cluster.       |
| `no file`    | The variable is in the cluster, but no spec file describes it.    |
| `unknown`    | The cluster refuses to show the items, so nd cannot compare them. |

If the variables are in more than one namespace, `nd var list` shows each path as
`namespace/path`. Only `nd var get` prints values. `list`, dry runs, confirmations,
and error messages show key names only.

`nd var list`, `get`, `set`, `unset`, and `delete` use the namespace from
`--namespace`. If you do not give the flag, they use the namespace from the
environment or the config file, and then `default`. `list` and `get` accept `*` to
read every namespace. `set`, `unset`, and `delete` change one namespace, so they
fail with `*`.

`nd var push` makes a variable match its file exactly. Keys that the file lacks are
removed from the cluster variable. If a push removes keys, nd lists them and asks
for confirmation, unless you pass `--force` (`-f`). Use `--all` to push every spec
file without the selection prompt, and `--dry-run` (`-n`) to see the key changes
without a write.

`nd var set` changes only the keys you name and keeps the other keys. It creates the
variable if it does not exist. Each argument takes one of four forms:

| Form           | Stored value                                                      |
| -------------- | ----------------------------------------------------------------- |
| `KEY=VALUE`    | The literal text `VALUE`.                                         |
| `KEY=@FILE`    | The exact contents of `FILE`, including a trailing newline.       |
| `KEY=-`        | The exact text read from stdin, including a trailing newline.     |
| `KEY`          | The text you type at a prompt that does not echo it.              |

`nd var unset` removes the keys you name. It fails without a write if a key is not in
the variable. Nomad does not store a variable with no items, so removing every key
fails. Use `nd var delete` to remove the variable.

If a spec file describes the variable and the result of `set` or `unset` holds other
items than the file, nd prints a warning. The next `nd var push` of that file
restores the items of the file.

`nd var delete` removes a variable from the cluster and confirms first unless you
pass `--force`. It leaves the spec file on disk, so `nd var push` recreates the
variable from that file. Every write sends the index that nd read, so a write fails
if the variable changed in the meantime. nd reports the failure and does not retry.

```bash
nd var list                              # compare every variable with its file
nd var push --all --dry-run              # preview the key changes
nd var push web                          # write one file, confirm before removals
nd var set nomad/jobs/web api_key=@key.txt db_host=db.example.com
nd var get nomad/jobs/web api_key        # print one value, with no trailing newline
nd var unset nomad/jobs/web db_host
nd var delete nomad/jobs/web --force
```

### Running from scripts and cron

Every prompt needs a real terminal on both stdin and stdout. Off one, `nd` fails with
a non-zero exit and names the flag or argument that makes the choice for it,
rather than assuming an answer. So a scripted run must resolve its own choices: name
the job or volume instead of relying on the picker, and pass `--force` (or `--clean`
for `nd run`'s dead-job cleanup) to skip a confirmation.

For variables, give `nd var set` each value as `KEY=VALUE`, `KEY=@FILE`, or `KEY=-`,
because a bare `KEY` prompts for the value. Name a variable or pass `--all` to
`nd var push`, and pass `--force` to `nd var push` and `nd var delete`.

```bash
nd stop web --force        # works unattended
nd stop                    # fails: nothing named a job to stop
nd stop web                # fails: nothing answered the confirmation
```

`nd signal` takes no confirmation. To run it from cron, name the job, and name the task
when the job has more than one. If the job has more than one running allocation, also
pass `--all-allocs`:

```bash
nd signal ezbak -s SIGUSR1                   # works unattended
nd signal ezbak -s SIGUSR1 -t db             # name the task too when the job runs several
nd signal web -s SIGHUP -t api --all-allocs  # works with several allocations
nd signal web -s SIGHUP                      # fails when "web" has more than one allocation
```

A named job that is not running is an error, not a no-op, so a scheduled trigger fails
loudly instead of silently doing nothing.

`nd restart` follows the same rules. Without `--task`, it never asks for a task, so
naming a job with one running allocation is enough.

### JSON output for scripts and agents

Add `--json` to `nd list`, `nd var list`, or `nd var get NAME`, or to `nd status` with
a job name, `--hosts`, `--usage`, or none of them, to get the result as one JSON
document. Stdout holds only the JSON.
Errors and `-v` output go to stderr, so you can pipe stdout to `jq`.

| Command                    | Output                                                                                                                                                                                                                                                                  |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `nd list --json`           | An array of `{job, status, file}`. The status is the Nomad job status, or `not deployed`. `job` is `null` when the job name in the file is not resolved.                                                                                                                |
| `nd status --json`         | An object with `health`, `cluster`, `servers`, `nodes`, `jobs`, `allocations`, `volumes`, `deployments`, and `problem_evaluations`.                                                                                                                                     |
| `nd status --hosts --json` | The same object, with a `hosts` array. Each host has a `role` (`client`, `server`, or `leader`) and lists its jobs with a `started_at` time, or `null` when Nomad has none. `id` is `null` for a server with no client agent.                                           |
| `nd status --usage --json` | The same object, with a `usage` array. Each host has its CPU and memory use, and a `tasks` array with each task's `cpu_mhz`, `memory_bytes`, and `memory_limit_bytes`. `cpu_capacity_mhz` excludes the CPU reserved for the OS. A figure is `null` when Nomad has none. |
| `nd status NAME --json`    | An object with only a `jobs` array. Each matching job has its `namespace`, `urls`, and `allocations`. Each allocation has `ports` and `tasks`. Logs are omitted.                                                                                                        |
| `nd var list --json`       | An array of `{path, namespace, state, keys, job, modified, file}`. `keys` holds key names, never values. `job`, `modified`, and `file` are `null` when there is no job, cluster variable, or spec file.                                                                  |
| `nd var get NAME --json`   | An object with the variable's `path`, `namespace`, and `items`, values included. `--json` cannot be used with `KEY`.                                                                                                                                                     |

Each job in `nd status --json` has two statuses. `status` is the status that `nd`
shows, and it can be `degraded`. `nomad_status` is the status that Nomad reports.
Times use ISO 8601 in UTC.

```bash
# Names of jobs that are not running cleanly
nd status --json | jq -r '.jobs[] | select(.status != "running") | .name'
```

In `nd status NAME --json`, these values can be `null`:

- `urls` is `null` if `nd` found no URL and could not read the services of some
  allocations.
- `services` of a port is `null` if `nd` could not read the services of the allocation.
  `ports` then lists only the reserved ports.
- `cpu_mhz`, `memory_bytes`, and `memory_limit_bytes` are `null` for a task that is not
  running, or if Nomad has no figure.
- `started_at` is `null` if no task of the allocation has a start time.
- `label` is `null` for a service address that matches no reserved port.

`urls_complete` is `false` if `nd` could not read the services of some allocations. The
`urls` array can then omit some URLs.

### Verbosity

Add `-v` for debug output or `-vv` to trace each API request with timings. The flag
works before or after the subcommand.

```bash
nd status -v
nd -vv run web
```

## Contributing

To set up a development environment, run the checks, and submit a change, read
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
