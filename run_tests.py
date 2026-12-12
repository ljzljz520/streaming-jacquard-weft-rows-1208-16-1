"""一键跑全部单元测试（标准库 unittest，无需 pytest）。"""

import os
import sys
import unittest

if __name__ == "__main__":
    root = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, root)
    # 先确保样稿随测试包就位。
    from tools.sample_maker import write_sample_package

    write_sample_package(os.path.join(root, "samples"))

    loader = unittest.TestLoader()
    suite = loader.discover(os.path.join(root, "tests"), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
