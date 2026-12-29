# pyylmao-commands

Optional IRC commands and LLM tools for pyylmao. Each directory under
`commands/` is a command package. In the bot's `config.json`, add this Git
repository and list the commands you want to run.

```json
{
  "command_repositories": ["https://github.com/waveplate/pyylmao-commands.git"],
  "enabled": ["ping"]
}
```

pyylmao looks for missing enabled commands at startup. It preserves local command
directories and installs Python requirements for the enabled commands and their
dependencies. The optional `_command_dependencies.json` lists sibling packages
needed by a command. Installing a sibling leaves its IRC triggers and tools
disabled unless it is also in `enabled`. Optional KV defaults are in
`_kv_initial.json`.

Start with `ping`. Configure provider credentials and storage for other commands
as needed. `img2irc` and `anagram` use native Python wheels compatible with the
bot's interpreter and platform. Figlet and toilet commands use their system
executables. Restrict `cmd`, `eval`, and script-backed scheduling to trusted
operators before enabling them.

`crt` prints its results in IRC. To also publish the full listing, configure
`commands.crt.base_url` with a `{filename}` placeholder and set
`commands.crt.www_root` to the directory served by that URL if you use a
directory other than `www` in the bot checkout.

Runtime KV snapshots, trade records, and per-command Git histories belong on the
operator's machine.
