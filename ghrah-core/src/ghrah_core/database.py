"""兼容原有导入路径。"""

import sys

from .persistence import database

sys.modules[__name__] = database
