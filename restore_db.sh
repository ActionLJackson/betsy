#!/bin/bash
set -e

pg_restore -U postgres -h localhost -w --clean --if-exists -d sports sports.bak
pg_restore -U postgres -h localhost -w --clean --if-exists --schema=public -d sports public_schema.bak
pg_restore -U postgres -h localhost -w --clean --if-exists --schema=temp -d sports temp.bak
