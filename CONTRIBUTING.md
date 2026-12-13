# Contributing

Thanks for helping make AI tools for markets better. Contributions of every size are welcome.

## Ways to help

- **Report a bug** with the bug report template: what you ran, what you expected, what happened.
- **Request a build** with the build request template: the model or tool, and what it could do for markets.
- **Improve a build:** fixes, new features, better tests, clearer docs.
- **Add a build:** open an issue first so we can agree on the scope.

## How builds are organized

There is no fixed layout. Each build lives in its own folder and takes whatever shape it needs: a single module, an agent system, an MCP server, a notebook, a full pipeline.

The only must have is a README inside the folder that gets someone from clone to a working result.

## Pull requests

1. Fork the repo and create a branch from `main`.
2. Keep changes inside one build folder where you can.
3. Add or update tests where the build has them. Every number in a README should come from something you can run.
4. Run whatever checks that build's README describes.
5. Open the pull request with the template filled in.

## Working on Quant Desk MCP

```bash
cd quant-desk-mcp
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest && ruff check .
```

Good places to start: [a signal](quant-desk-mcp/docs/strategies.md#add-a-signal), [a broker](quant-desk-mcp/docs/brokers.md), or anything on the [roadmap](quant-desk-mcp/ROADMAP.md).

Changes to the order path need a test that fails without them. A way past a risk check is a security bug: see [SECURITY.md](SECURITY.md) and report it privately.

## Standards for every build

- **No lookahead.** Anything used in a backtest may only read data available at that point in time.
- **Reproducible.** Same inputs, same outputs. Pin the versions you depend on.
- **Measured, not claimed.** Describe what was tested and what was not.
- **Readable.** Clear code and clear docs, at whatever depth the build needs.
- **No secrets.** Never commit API keys, credentials or private data.

## License

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE).
