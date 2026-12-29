"""测试运行时不把 mock 模型失败写入生产日志 reports/system.log。"""
from src.logging_module import application_logger


def pytest_configure(config):
    application_logger.log_file = None
