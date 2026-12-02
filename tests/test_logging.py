import logging
from logging.handlers import RotatingFileHandler

from app.logging_setup import configure_logging


def test_file_handler_writes_and_reconfigure_does_not_duplicate(tmp_path):
    path = tmp_path / "logs" / "app.log"
    configure_logging(logging.INFO, path)
    configure_logging(logging.INFO, path)  # 두 번 불러도 핸들러가 겹치지 않는다
    logging.getLogger("app.test").info("hello %s", "world")
    for h in logging.getLogger().handlers:
        h.flush()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len([line for line in lines if "hello world" in line]) == 1
    assert "INFO app.test" in lines[0]
    configure_logging(logging.WARNING, None)  # 다른 테스트에 파일 핸들러를 남기지 않는다
    ours = [h for h in logging.getLogger().handlers if getattr(h, "ggeol", False)]
    assert len(ours) == 1 and not isinstance(ours[0], RotatingFileHandler)


def test_suffix_gives_each_process_its_own_file(tmp_path):
    path = tmp_path / "app.log"
    configure_logging(logging.INFO, path, suffix="recompute")
    logging.getLogger("app.test").warning("cron line")
    configure_logging(logging.WARNING, None)
    assert (tmp_path / "app.recompute.log").read_text(encoding="utf-8").count("cron line") == 1
    assert not path.exists()
