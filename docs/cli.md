# kjob reference

`kjob` creates, lists, inspects, follows and deletes platform jobs (D16, D24).

- **Writes** (`create`, `delete`) go through the job API with a token. They get the API's validation, chart settings, counters and owner, and they retry 502, 503, 504 and connection errors with backoff.
- **Reads** (`list`, `inspect`, `logs`, `wait`) use the Kubernetes API with your kubeconfig and need read rights only: jobs, pods, pods/log and events in the namespace (the chart's Role `jobplatform-viewer`).
- **`login`** gets a token for the API and stores it.

Point kubectl at the cluster first: `kubectl config use-context kind-jobplatform`.

Global options:

| Option | Environment variable | Default |
|--------|----------------------|---------|
| `-n`, `--namespace` | `KJOB_NAMESPACE` | `jobs` |
| `--context` | none | the current kubectl context |
| `--server` | `KJOB_SERVER` | `http://jobs.localtest.me` |
| `--token` | `KJOB_TOKEN` | the file of `kjob login` (`KJOB_TOKEN_FILE`, default `~/.config/kjob/token`). The kubeconfig's bearer token only with `KJOB_USE_KUBECONFIG_TOKEN=1` |

Prefer `KJOB_TOKEN` or the token file to `--token`: a command-line option ends up in the shell history.

## Install

```bash
make install
kjob --version
# Repository on a Windows drive (/mnt/c)? Put the venv on the Linux side:
#   export VENV=$HOME/.venvs/k8infra; make install
```

`make install` runs `make app-install` and `make cli-install` with the same venv. `make cli-install` alone installs only what `kjob` needs and links it. Both link `$(VENV)/bin/kjob` into `BIN_DIR` (default `~/.local/bin`, which must be on `PATH`), so `kjob` runs from any shell without activating the venv. `make cli-uninstall` removes the link. Without the API extras, `make stress`, `make chaos` and `make scripts-test` stop with `missing Python packages ... Run: make install`.

`make cli-install` runs `pip install -e application` and then `pip install -e "cli[dev]"`. The order matters: `kjob` needs the `jobplatform` package from `application/`, which is not on a package index, so pip can only find it if it is already installed.

## Login

`make cluster-up` already stores a token of the user `demo`. To get a new one, or one for another user:

```bash
kjob login                      # user demo, valid 24 hours
kjob login --user alice --duration 3600
```

`kjob login` asks the Kubernetes API for a ServiceAccount token (TokenRequest) for the audience `job-api` and writes it to `~/.config/kjob/token` with mode 600. The Kubernetes API itself does not accept that token. Your kubeconfig needs the right to create tokens for that ServiceAccount (`serviceaccounts/token` `create` in `jobplatform-users`). The Kind admin kubeconfig has it. Without it, an admin runs `make user-token NAME=alice` and hands the token over.

`kjob` never sends your kubeconfig credential to the API by default: it is a credential for the Kubernetes API. On a cluster whose identity provider issues tokens with the audience `job-api`, set `KJOB_USE_KUBECONFIG_TOKEN=1` and `kjob` uses the kubeconfig's bearer token when no token file exists. `kjob` does not follow redirects, so a token never goes to another address.

Errors:

```text
$ kjob create test-job -c true          # no or expired token
Error: authentication failed: the token is not valid. Run `kjob login` or set KJOB_TOKEN
$ kjob delete test-job                  # user not in a submitter group
Error: not allowed: system:serviceaccount:jobplatform-users:bob may not delete jobs.jobplatform.io
```

## Usage

Commands: `login`, `create`, `list`, `inspect`, `delete`, `logs [-f]` and `wait [--timeout SECONDS]`. `list` and `inspect` accept `-o json`. `wait` exits 0 for Completed, 1 for Failed and 2 on timeout. Any other failure exits 1 with one line on stderr.

```text
$ kjob create test-job --command 'sleep 60'
Job test-job created
$ kjob create test-job --command 'sleep 60'
Job test-job already exists, unchanged
$ kjob create test-job --command 'sleep 90'
Error: job test-job already exists with a different command
# exit code 1
$ kjob list
NAME       STATUS      AGE
test-job   Running     2m
job-123    Failed      3h
$ kjob list --status failed
NAME      STATUS      AGE
job-123   Failed      3h
$ kjob inspect job-123
Job: job-123
Status: Failed
Pod: job-123-x72ks
Node: worker-02
Restarts: 3
Reason: OOMKilled
Attempts: 1
Exit code: 137
Message: out of memory
Started: 2026-11-27T11:59:00Z
Finished: 2026-11-27T12:00:00Z
Command: stress --vm 1
Events:
  TYPE      REASON       AGE   MESSAGE
  Warning   OOMKilling   1m    Memory cgroup out of memory
$ kjob inspect job-124
Error: job job-124 not found
# exit code 1
$ kjob wait test-job --timeout 4
Error: timed out after 4s waiting for job test-job (Running)
# exit code 2
$ kjob wait job-123
Job job-123 failed
# exit code 1
$ kjob delete test-job
Job test-job deleted
$ kjob list -o json
{
  "items": [
    {
      "name": "job-123",
      "uid": "7d1f3a52-0c6e-4a58-9e1b-3f2c8d4a6b10",
      "status": "Failed",
      "command": "stress --vm 1",
      "createdAt": "2026-11-27T09:00:00Z",
      "startTime": "2026-11-27T11:59:00Z",
      "completionTime": "2026-11-27T12:00:00Z"
    }
  ]
}
```

## Man page

pip does not install man pages, so copy them by hand:

```bash
make man
mkdir -p ~/.local/share/man/man1
cp cli/man/*.1 ~/.local/share/man/man1/
man kjob
```

If `man` does not find the page, add the directory: `export MANPATH="$HOME/.local/share/man:$(manpath)"`. Pages for subcommands are `man kjob-inspect` and `man kjob-wait`.
