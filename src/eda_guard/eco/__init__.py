"""Gate L5：面向 .eprj3 的 ECO 增量改版语义 Diff 与高危风险拦截引擎。"""

from eda_guard.eco.diff_engine import compare_projects, run_l5_eco_gate

__all__ = ["compare_projects", "run_l5_eco_gate"]
