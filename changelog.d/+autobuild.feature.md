`knowledge.py autobuild` rebuilds on its own: it waits until the data folder has been unchanged for 90 seconds
(`--quiet-seconds`), rebuilds once, and goes again if the data changed meanwhile. Only one waits at a time.
`knowledge.py autobuild --install` installs a macOS launch agent that starts it whenever the data folder changes; its
log is `~/Library/Logs/knowledge-autobuild.log`.
