# Security

These builds can sit in front of real brokerage accounts, so a way around a risk check is a security bug.

**Report privately:** open a [security advisory](https://github.com/ruuOnChain/Build-With-RuuOnChain/security/advisories/new).
If that is not available to you, send a DM to [@RuuOnChain](https://x.com/RuuOnChain) and ask for a private channel. Please do not post details in public first.

Worth reporting:

- an order that reaches the broker without passing every check
- an agent that can approve, resume, or send a strategy live
- one ticket that becomes two orders
- a change to the audit log that `quantdesk audit verify` does not notice, beyond the limits written in the docs
- broker keys or other secrets that reach the agent, the logs or the dashboard

Include the policy file without secrets, the calls you made, and what happened.

Only the latest release gets fixes. What the desk defends against, and what it does not, is in
[quant-desk-mcp/docs/security.md](quant-desk-mcp/docs/security.md).
