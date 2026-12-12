"""双端共享的素材解析插件。依赖在命中平台后才加载。"""
from .bridge import PLATFORM_NAMES, parse_material

__all__ = ['parse_material', 'PLATFORM_NAMES']
