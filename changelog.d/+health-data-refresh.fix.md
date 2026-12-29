The measurements step loads every DEXA scan and blood result in the vault database, each cited to its own report.
It used to skip any scan the config did not list, drop most blood tests, and cite every blood draw to one report.
The background rebuild now also watches the client input files; run `know autobuild --install` again to turn that on.
