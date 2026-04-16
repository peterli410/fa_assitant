import logging

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(filename)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    force=True
)

logger = logging.getLogger(__name__)


class AgentLogger:
    _enabled = True  # 全局开关

    @classmethod
    def enable(cls):
        cls._enabled = True

    @classmethod
    def disable(cls):
        cls._enabled = False

    @classmethod
    def _log(cls, level, msg):
        if not cls._enabled:
            return
        logger.log(level, msg)

    @classmethod
    def info(cls, msg):
        cls._log(logging.INFO, msg)

    @classmethod
    def error(cls, msg):
        cls._log(logging.ERROR, msg)

    @classmethod
    def debug(cls, msg):
        cls._log(logging.DEBUG, msg)