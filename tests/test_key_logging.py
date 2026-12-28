import unittest
from datetime import datetime

from src.logging_module import application_logger


class KeyLoggingTest(unittest.TestCase):
    def test_log_timestamp_uses_system_timezone(self):
        application_logger.info("时区测试")
        entry = application_logger.get_entries(limit=1)[0]
        timestamp = datetime.fromisoformat(entry["timestamp"])
        self.assertIsNotNone(timestamp.tzinfo)
        self.assertEqual(timestamp.utcoffset(), datetime.now().astimezone().utcoffset())

    def test_key_logs_are_printed_to_buffer(self):
        application_logger.info("开始处理第1张图片，共4张：同步练习.jpg")
        application_logger.info("第1张图片处理成功：同步练习.jpg")
        application_logger.warning("切换视觉模型：主模型=qwen38，备用模型=deepseek，原因=JSON解析失败")
        application_logger.info("辅导材料生成开始：学生=妹妹，学科=英语")
        application_logger.info("PDF生成成功：文件=周末补习教材.pdf")

        entries = application_logger.get_entries(limit=20)
        messages = "\n".join(entry["message"] for entry in entries)
        self.assertIn("开始处理第1张图片", messages)
        self.assertIn("第1张图片处理成功", messages)
        self.assertIn("切换视觉模型", messages)
        self.assertIn("辅导材料生成开始", messages)
        self.assertIn("PDF生成成功", messages)


if __name__ == "__main__":
    unittest.main()
