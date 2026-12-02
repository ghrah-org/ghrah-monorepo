"""兼容原有导入路径。"""

import sys

from .communication import submission

sys.modules[__name__] = submission
