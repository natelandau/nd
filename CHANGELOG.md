## v0.10.0 (2026-12-10)

### Feat

- **var**: add commands to manage Nomad variables (#30)

## v0.9.0 (2026-12-03)

### Feat

- **status**: show the details of one job by name (#29)
- **ui**: scroll live views taller than the terminal (#26)
- **status**: add a live CPU and memory usage view (#24)
- **logs**: follow every task of a job in one view (#23)

### Fix

- **jobs**: find and match job files the way Nomad does (#28)
- **update**: start stopped jobs again after Ctrl-C (#27)

## v0.8.0 (2026-11-26)

### Feat

- **signal**: signal every allocation, or one by ID (#20)
- **status**: show server-only hosts in --hosts (#19)
- **output**: add --json to list and status (#18)
- **restart**: add a command to restart tasks in place (#17)
- **run**: show why a deploy failed (#16)
- **doctor**: flag jobs that differ from their local files (#15)
- **doctor**: add a cluster health check command (#14)

### Fix

- accept nd --hosts and stop early deploy success (#21)
- **run**: show registering before a service job is placed
- **config**: let env vars override the config file (#9)

### Refactor

- **targets**: report selection failures from main (#22)
- **jobfiles**: share spec-file discovery with volumes (#12)
- **commands**: share command helpers and outcomes (#11)
- **nomad**: simplify the API client and models (#10)

## v0.7.0 (2026-10-12)

### Feat

- support python 3.15 (#5)

## v0.6.0 (2026-07-26)

### Feat

- **signal**: send a signal to a running task (#3)
- **exec**: run a command in a task (#2)
- **status**: surface partially-failed jobs as degraded

### Fix

- **status**: show host addresses in the --hosts view
- **status**: stop crashing on a timestamp with no UTC offset

## v0.5.0 (2026-07-03)

### Feat

- **run**: offer to purge a leftover dead job before deploying
- **stop**: color still-draining allocations yellow, read "stopped"
- **update**: keep the stopped version visible during redeploy

## v0.4.0 (2026-06-30)

### Feat

- **select**: match job and volume names by substring, not prefix
- **volume**: confirm before deleting host volumes unless --force

### Fix

- **update**: describe job-name matching as substring in --help

### Refactor

- **commands**: share scaffolding across run, stop, and update

## v0.3.0 (2026-06-24)

### Feat

- **update**: add the nd update command to recreate running jobs
- **ui**: make run, stop, and volume result panels easier to read

### Fix

- **status**: show accurate cluster health with a clearer dashboard
- **run**: show the live rollout when re-running a stopped job
- no longer report healthy deploys and stops as failed

## v0.2.0 (2026-06-23)

### Feat

- **list**: add --hide-running flag to filter out running jobs
- **cli**: default bare nd to the status dashboard
- **cli**: detach stops and deploys, and target volumes by name
- **volume**: manage Nomad dynamic host volumes from the CLI
- **cli**: add the exec and logs commands
- **alloc**: resolve a job, allocation, and task to act on
- **nomad**: run exec sessions and log streams through the binary
- **nomad**: target the configured cluster for binary calls
- **cli**: add list, plan, and run commands
- **jobfiles**: discover job files and wrap the nomad binary
- **nomad**: add job register, deployments, and deployment model
- **ui**: add shared rendering, selection, and tunable primitives
- **status**: show where allocations run across the cluster
- **clean**: add command to run cluster garbage collection
- **stop**: add command to stop running Nomad jobs
- **cli**: add root application with version and verbosity
- **status**: add cluster status command
- **nomad**: add server, deployment, and evaluation endpoints
- **nomad**: add resource layer and client facade
- **nomad**: add async transport with pagination
- **nomad**: add msgspec response models
- **nomad**: add config and error hierarchy

### Fix

- **stop**: watch jobs drain fully before purging them

### Refactor

- **ui**: replace the link helpers with a WebUi builder
- **binary**: replace the binary wrappers with a NomadBinary class
- group the resolution layer into an nd.targets package
- group the nomad binary wrappers into an nd.binary package
- make exec/logs filtering and the no-spec view explicit
- **commands**: share the exec/logs target-and-binary tail
- **ui**: extract a shared concurrent live-panel orchestrator
- **commands**: share the verbosity and progress-step wiring
- **status**: split the command into report, render, and wiring
- **models**: share fields via struct inheritance
- apply behavior-preserving cleanups across the package
- **commands**: rebuild status and stop on the shared ui layer
- **nomad**: hoist paginated list into BaseResource helper

### Perf

- **jobspec**: resolve the nomad binary once per command, not per file
