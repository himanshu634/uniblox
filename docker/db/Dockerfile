# Local development database. Not for production.
FROM postgres:17

# Scripts in this folder run once, when the data volume is empty.
COPY init/ /docker-entrypoint-initdb.d/
