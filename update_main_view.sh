#!/bin/bash
psql -U postgres sports < new_schema.sql
psql -U postgres sports < main_view.sql