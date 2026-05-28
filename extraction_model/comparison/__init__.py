"""
comparison package
==================
Public API: compare_extractions(data_a, data_b, source_type_a, source_type_b)
"""

from .core import compare_extractions
from .split_plugin import _compare_split_plugin_order_table

__all__ = ["compare_extractions", "_compare_split_plugin_order_table"]
