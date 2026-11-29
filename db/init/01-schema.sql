-- 최초 실행 시 한 번만 적용됩니다 (db-data 볼륨이 비어 있을 때)
-- 이 파일을 UTF-8로 읽도록 지정 (없으면 한글이 깨져서 저장됨)
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS messages (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    name       VARCHAR(30)  NOT NULL,
    content    VARCHAR(300) NOT NULL,
    created_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
) DEFAULT CHARSET = utf8mb4;

INSERT INTO messages (name, content) VALUES ('NoShut', '서버가 정상 동작 중입니다.');
