#!/bin/bash
set -e

PGHOST="${PGHOST:-localhost}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-postgres}"
PGDATABASE="${PGDATABASE:-sports}"

echo "Dumping PostgreSQL temp schema to temp.bak..."
pg_dump -U "$PGUSER" -h "$PGHOST" -p "$PGPORT" -w --format=custom -Z9 --schema=temp --file=temp.bak "$PGDATABASE"

CHANGED_FILES=""
if [ -n "$(git status --porcelain temp.bak)" ]; then
    CHANGED_FILES="temp.bak"
fi
if [ -n "$(git status --porcelain vsin_cookies.pkl)" ]; then
    CHANGED_FILES="$CHANGED_FILES vsin_cookies.pkl"
fi

if [ -n "$CHANGED_FILES" ]; then
    echo "Changes detected in$CHANGED_FILES. Committing and pushing to master..."
    git add $CHANGED_FILES
    git commit -m "Update state ($CHANGED_FILES) [skip ci]"
    git push origin master
else
    echo "No changes detected in temp.bak or vsin_cookies.pkl; skipping commit."
fi
