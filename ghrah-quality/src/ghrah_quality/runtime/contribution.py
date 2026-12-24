"""质检模块向 Observer 声明的实例能力坞贡献。"""

OBSERVER_CONTRIBUTIONS: tuple[dict[str, object], ...] = (
    {
        "point": "instance.dock",
        "id": "quality",
        "label": "质检",
        "order": 20,
        "icon": "QualityIcon",
        "view": "QualityView",
    },
)
