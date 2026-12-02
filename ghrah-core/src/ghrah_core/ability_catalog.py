"""兼容原有导入路径。"""

import sys

from .ability import catalog

sys.modules[__name__] = catalog
