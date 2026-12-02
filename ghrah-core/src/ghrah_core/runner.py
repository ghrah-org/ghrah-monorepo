"""兼容原有导入路径。"""

import sys

from .chat import runner

sys.modules[__name__] = runner
