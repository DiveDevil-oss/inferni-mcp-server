# Security

Inferni MCP gives an AI assistant a view of your PC, so security problems matter.

## Reporting a problem

Please don't open a public issue for a security problem. Message the maintainers privately on the
[Inferni Discord](https://discord.gg/WW8snzSW68), or use GitHub's **Report a vulnerability** button on
the Security tab of this repository.

Examples of what to report:

- A secret (token, password, key) reaching the AI despite redaction.
- A way for the AI to run a command that isn't in the config or Inferni App Manager.
- Control tools being available while `allow_control` is off.

## Design

- Read-only unless `allow_control` is turned on; control tools don't exist otherwise.
- Only commands from the user's own config or App Manager can be started.
- Talks over stdio only; no network ports.
