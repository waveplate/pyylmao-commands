# dccbin

Receives DCC SEND offers as a normal command with `trigger_on = 'ctcp'`.
The IRC adapter forwards the CTCP payload as `event.text`; the command receives
the sender in `event.nickname` and the IRC connection through constructor injection.

All DCC behavior lives in this command directory: socket transfers and ACKs,
file validation, upload links, notifications, metadata, and retention cleanup.
Successful uploads broadcast their download link to every channel in the bot's
live channel list through the global `pyylmao.connector.connection` proxy,
supporting both adapter-based and legacy bot layouts. When no bot instance is
exposed, the command uses the IRC channel-state store, as the IRC tools do.
The core adapter only dispatches CTCP events and handles standard CTCP replies.

Settings live in `commands.dccbin`: `web_root`, `max_file_size`,
`file_retention_length`, `allowed_mimetypes`, `connection_timeout`, and
`download_uri`. Upload metadata is stored in `commands.dccbin.uploads`.
Set `download_uri` to the public URL that serves files from `web_root`, using
`{filename}` where the uploaded filename belongs.

`_uploads.py` starts a cleanup worker on the first offer and runs it every
60 seconds. The worker stops when the command is disabled or reloaded; the
next offer starts maintenance again. Transfers run in separate daemon threads.
Command files can be edited through the normal command management tools.
