-- 최초 실행 시 한 번만 적용됩니다 (db-data 볼륨이 비어 있을 때)
-- 이 파일을 UTF-8로 읽도록 지정 (없으면 한글이 깨져서 저장됨)
SET NAMES utf8mb4;

-- 자료실 글. 첨부파일 본문은 파일 서버에, 파일 정보만 여기에 저장
CREATE TABLE IF NOT EXISTS posts (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    name       VARCHAR(30)  NOT NULL,
    content    VARCHAR(500) NOT NULL,
    file_id    CHAR(32)     NULL,
    file_name  VARCHAR(255) NULL,
    file_size  INT UNSIGNED NULL,
    created_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_file_id (file_id)
) DEFAULT CHARSET = utf8mb4;

INSERT INTO posts (name, content) VALUES ('NoShut', '자료실이 열렸습니다. 웹·파일·DB 서버가 모두 정상 동작 중입니다.');
