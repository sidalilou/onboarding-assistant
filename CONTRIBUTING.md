# Contributing

This project welcomes contributions and suggestions. Most contributions require you to agree to a
Contributor License Agreement (CLA) declaring that you have the right to, and actually do, grant us
the rights to use your contribution. For details, visit
[Contributor License Agreements](https://cla.opensource.microsoft.com).

When you submit a pull request, a CLA bot will automatically determine whether you need to provide
a CLA and decorate the PR appropriately (e.g., status check, comment). Simply follow the instructions
provided by the bot. You will only need to do this once across all repos using our CLA.

This project has adopted the [Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information see the [Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or
contact [opencode@microsoft.com](mailto:opencode@microsoft.com) with any additional questions or comments.

## Development setup

Requires Python 3.12 (3.11 minimum).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev,hosted,workiq]" -r mcp-server/requirements.txt
```

The `hosted` and `workiq` extras install the Foundry hosting and Microsoft 365 Agents SDKs used by
the agent host; `mcp-server/requirements.txt` adds the MCP server dependencies. The test suite
needs all of them, as in CI.

## Running the checks

```bash
python -m pytest -q
python tools/anonymization_guard.py --all
```

The anonymization guard blocks client-identifying content. Enable it as a pre-commit hook once
per clone:

```bash
git config core.hooksPath .githooks
```

All data in this repository must remain fictional. Never commit secrets, tenant identifiers,
real names or customer documents.

## Commit conventions

Use short, prefixed commit messages:

- `feat:` new behavior
- `fix:` bug fix
- `docs:` documentation only
- `chore:` tooling, scripts, packaging or maintenance

## Pull requests

Keep pull requests focused, make sure the checks above pass, and update the documentation when
behavior or setup changes. The pull request template lists the expected checklist.
