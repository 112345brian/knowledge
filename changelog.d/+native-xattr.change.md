A build reads where downloaded files came from through macOS's own library instead of starting the `xattr` program up to
three times per file: about 1.5 seconds less per build. The `xattr` program is still used if the library can't be loaded.
