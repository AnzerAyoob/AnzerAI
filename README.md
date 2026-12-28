# AnzerAI

AnzerAI is the MIT-licensed public client for a separate private service. The client submits GitHub issue, pull request and markdown task-file references over a versioned JSON API.

Core validates an approved GitHub workflow run, actor, and target before issuing an admission receipt. The example workflow starts on a manual issue or task-file dispatch, the `anzerai` issue label, an `/anzerai fix` issue comment, or a commit to a markdown task file. It then builds a snapshot, requests a patch, optionally verifies it with small repair rounds, and opens a pull request with a branch and commit. A task-file run also adds a result markdown file next to the task file and empties the prompt file in the pull request. Local development and offline tests are complete; live GitHub validation is pending.

- [Set up a GitHub workflow](docs/SETUP.md)
- [Authorization](docs/AUTHORIZATION.md)
- [Security](docs/SECURITY.md)
- [GitHub intake protocol v2](docs/protocol-v2.md)
- [Job lifecycle protocol v3](docs/protocol-v3.md)
- [Inference and analysis protocols](docs/API.md)
- [Read-only repository analysis](docs/ANALYSIS.md)
- [Bring your own provider key](docs/BYOK.md)
- [Public bridge for a private Core](docs/BRIDGE.md)
- [Issue trigger and pull request delivery](docs/DELIVERY.md)
- [Work from a markdown task file](docs/TASK_FILES.md)
- [Legacy development protocol v1](docs/protocol-v1.md)
- [Roadmap](docs/ROADMAP.md)
- [Architecture decision](docs/CORE_ARCHITECTURE.md)

## Development

Use Python 3.12.

~~~sh
python -m pip install ruff==0.17.6
python -m unittest discover -s tests -v
python -m compileall -q anzerai_client tests
python -m ruff check .
python -m ruff format --check .
~~~

See [LICENSE](LICENSE).
