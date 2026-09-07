#!/bin/bash
set -e

PGHOST="${PGHOST:-localhost}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-postgres}"
PGDATABASE="${PGDATABASE:-sports}"

echo "Dumping PostgreSQL temp schema to temp.bak..."
pg_dump -U "$PGUSER" -h "$PGHOST" -p "$PGPORT" -w --format=custom -Z9 --schema=temp --file=temp.bak "$PGDATABASE"

if [ -n "$(git status --porcelain temp.bak)" ]; then
    echo "Changes detected in temp.bak. Committing and pushing to master..."
    git add temp.bak
    git commit -m "Update temp.bak with latest pick alert IDs [skip ci]"
    git push origin master
else
    echo "No changes detected in temp.bak; skipping commit."
fi
