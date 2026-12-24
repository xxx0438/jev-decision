"""初始行业 / 产品类目与默认配置种子（Stage 1）。

用法（在 /workspace/jev-decision 下）::

    .venv/bin/python -m app.db.seed                 # 按 DATABASE_URL 建表并写入种子
    .venv/bin/python -m app.db.seed --db data/x.db  # 指定 SQLite 文件
    .venv/bin/python -m app.db.seed --list          # 只列出当前类目，不写入

规则：
- 幂等：只插入 ``(category_type, code)`` 尚不存在的类目。
- 可编辑：已经存在的类目（包括后来改过名称、说明、排序或已停用的）一律不覆盖、不重新启用。
- ``app_settings`` 只写入缺失的键，已有值不覆盖。这里不保存任何密钥。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.db.models import AppSetting, TaxonomyCategory

# (code, 显示名称, 给决策引擎看的定义与关键词提示)
SEED_INDUSTRIES: tuple[tuple[str, str, str], ...] = (
    ("automotive", "汽车及零部件", "automotive, vehicle, car parts, EV, 汽车, 汽车零部件"),
    ("heavy_equipment", "工程机械与重型设备", "heavy equipment, construction machinery, excavator, 工程机械, 重型设备"),
    ("industrial_machinery", "工业机械与设备制造", "industrial machinery, machine builder, OEM equipment, 工业机械, 设备制造"),
    ("aerospace", "航空航天", "aerospace, aviation, aircraft parts, 航空航天, 航空"),
    ("medical_devices", "医疗器械", "medical device, surgical, dental, 医疗器械, 医疗"),
    ("electronics", "电子与电气", "electronics, PCB, enclosure, connector, 电子, 电气"),
    ("robotics_automation", "机器人与自动化", "robotics, automation integrator, 机器人, 自动化"),
    ("energy", "能源（含新能源）", "energy, solar, wind, battery, oil and gas, 能源, 新能源"),
    ("hydraulics_pneumatics", "液压与气动", "hydraulic, pneumatic, valve, cylinder, 液压, 气动"),
    ("pumps_valves", "泵阀", "pump, valve, fluid control, 泵, 阀门"),
    ("rail_transport", "轨道交通与运输", "railway, rail transit, marine, 轨道交通, 船舶"),
    ("construction", "建筑与建材", "construction, building hardware, 建筑, 建材"),
    ("agriculture", "农业机械", "agricultural machinery, tractor, 农业机械, 农机"),
    ("consumer_products", "消费品与五金", "consumer products, hardware, appliance, 消费品, 五金"),
    ("other", "其他行业", "明确不属于以上任何行业"),
    ("unknown", "无法判断", "信息不足，无法判断所属行业"),
)

SEED_PRODUCT_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("precision_cnc_machining", "精密 CNC 加工件", "CNC machining, milling, turning, 5-axis, 精密加工, CNC 加工"),
    ("sheet_metal_fabrication", "钣金加工件", "sheet metal, bending, laser cutting, 钣金, 激光切割"),
    ("metal_stamping", "冲压件", "stamping, stamped parts, progressive die, 冲压"),
    ("injection_molding", "注塑件", "injection molding, plastic parts, 注塑, 塑胶件"),
    ("mold_tooling", "模具与工装", "mold, mould, tooling, die, fixture, 模具, 工装, 夹具"),
    ("die_casting", "压铸件", "die casting, aluminum casting, 压铸"),
    ("casting_forging", "铸造与锻造件", "sand casting, investment casting, forging, 铸造, 锻造"),
    ("metal_fabrication_welding", "金属结构与焊接件", "welding, fabrication, steel structure, 焊接, 金属结构"),
    ("surface_treatment", "表面处理", "anodizing, plating, powder coating, 表面处理, 阳极氧化, 电镀"),
    ("industrial_machinery", "工业机械设备", "industrial machine, production line, 工业机械, 生产线"),
    ("industrial_automation", "工业自动化设备", "automation equipment, PLC, robot cell, 自动化设备"),
    ("spare_parts", "备品备件", "spare parts, replacement parts, wear parts, 备件, 配件"),
    ("other", "其他产品", "明确不属于以上任何产品大类"),
    ("unknown", "无法判断", "信息不足，无法判断产品大类"),
)

# Connie 批准的默认打分权重（Stage 3 才会用于计算分数；这里只保存配置）。
DEFAULT_SCORING_WEIGHTS = {
    "intent": 35,
    "buying_stage": 25,
    "urgency": 15,
    "icp_and_business_email": 15,
    "completeness": 10,
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "scoring_weights_json": DEFAULT_SCORING_WEIGHTS,
    "default_reviewer_name": "founder",
}


def _seed_rows() -> list[tuple[str, str, str, str, int]]:
    rows = []
    for kind, items in (("industry", SEED_INDUSTRIES), ("product_category", SEED_PRODUCT_CATEGORIES)):
        for order, (code, label, description) in enumerate(items, start=1):
            rows.append((kind, code, label, description, order * 10))
    return rows


def seed_defaults(engine: Engine) -> dict[str, Any]:
    """插入缺失的种子类目和默认配置，返回插入数量。已有记录不改动。"""
    inserted_categories = 0
    inserted_settings = 0
    with Session(engine) as session, session.begin():
        existing = {
            (t, c) for t, c in session.execute(select(TaxonomyCategory.category_type, TaxonomyCategory.code))
        }
        for kind, code, label, description, order in _seed_rows():
            if (kind, code) in existing:
                continue
            session.add(
                TaxonomyCategory(
                    category_type=kind, code=code, label=label, description=description,
                    is_active=True, sort_order=order,
                )
            )
            inserted_categories += 1
        keys = set(session.execute(select(AppSetting.key)).scalars())
        for key, value in DEFAULT_SETTINGS.items():
            if key in keys:
                continue
            session.add(AppSetting(key=key, value=value))
            inserted_settings += 1
    return {
        "categories_inserted": inserted_categories,
        "settings_inserted": inserted_settings,
    }


def list_categories(engine: Engine) -> list[dict[str, Any]]:
    with Session(engine) as session:
        rows = session.execute(
            select(TaxonomyCategory).order_by(
                TaxonomyCategory.category_type, TaxonomyCategory.sort_order, TaxonomyCategory.id
            )
        ).scalars()
        return [
            {
                "category_type": r.category_type,
                "code": r.code,
                "label": r.label,
                "is_active": bool(r.is_active),
                "sort_order": r.sort_order,
            }
            for r in rows
        ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="创建 Inquiry Intelligence 数据表并写入初始类目（幂等，不覆盖已编辑的类目）")
    parser.add_argument("--db", help="SQLite 文件路径（默认使用 DATABASE_URL）")
    parser.add_argument("--url", help="数据库 URL（默认使用 DATABASE_URL）")
    parser.add_argument("--list", action="store_true", help="只列出当前类目")
    args = parser.parse_args(argv)

    from app.db.session import DatabaseConfigError, create_db_engine, init_database, resolve_database_url

    url = args.url
    if args.db:
        url = "sqlite:///" + str(Path(args.db))
    try:
        resolved = resolve_database_url(url)
        engine = create_db_engine(url)
        if args.list:
            output: dict[str, Any] = {"database": resolved, "categories": list_categories(engine)}
        else:
            result = init_database(engine, seed=True)
            output = {"database": resolved, **result, "categories": list_categories(engine)}
        engine.dispose()
    except DatabaseConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, **output}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
