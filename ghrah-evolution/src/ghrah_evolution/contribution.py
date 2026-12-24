"""自进化模块向 Observer 声明的实例能力坞贡献。"""

OBSERVER_CONTRIBUTIONS: tuple[dict[str, object], ...] = (
    {
        "point": "instance.dock",
        "id": "evolution",
        "label": "自进化",
        "order": 10,
        "icon": "EvolutionIcon",
        "view": "EvolutionView",
    },
)
