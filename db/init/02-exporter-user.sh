#!/bin/bash
# mysqld-exporter 전용 계정 (상태 조회 권한만, 동시 접속 3개 제한)
set -e

mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" <<-EOSQL
    CREATE USER IF NOT EXISTS 'exporter'@'%'
        IDENTIFIED BY '${EXPORTER_DB_PASSWORD}'
        WITH MAX_USER_CONNECTIONS 3;
    GRANT PROCESS, REPLICATION CLIENT, SELECT ON *.* TO 'exporter'@'%';
    FLUSH PRIVILEGES;
EOSQL
