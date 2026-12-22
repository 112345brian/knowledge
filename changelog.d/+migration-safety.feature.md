`knowledge.py db migrate` applies schema migrations to a database that is the source of truth, after a snapshot. A build
now refuses to replace such a database. No database is one yet: nothing changes for a database built from files.
