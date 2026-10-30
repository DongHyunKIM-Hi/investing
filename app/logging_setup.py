"""로그 설정: 콘솔(stdout)은 항상, LOG_FILE이 있으면 회전 파일에도 같은 내용을 남긴다.

앱(uvicorn)과 cron 스크립트(recompute·review)가 같이 써서 한 파일에 운영 기록이 모인다.
컨테이너는 compose가 /srv/data/logs/app.log 로 잡아 appdata 볼륨에 남는다.
로컬은 .env의 LOG_FILE로 켠다.
"""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 5
_MARK = "ggeol"  # 우리가 붙인 핸들러 표시 (다시 불러도 중복으로 쌓이지 않게)


def configure_logging(level: int = logging.INFO, file: Path | str | None = None) -> None:
    root = logging.getLogger()
    for h in [h for h in root.handlers if getattr(h, _MARK, False)]:
        root.removeHandler(h)
        h.close()
    formatter = logging.Formatter(FORMAT)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if file:
        path = Path(file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        )
    for h in handlers:
        h.setFormatter(formatter)
        setattr(h, _MARK, True)
        root.addHandler(h)
    root.setLevel(level)
