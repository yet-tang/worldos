from __future__ import annotations

import argparse
import json
from pathlib import Path

from .world_creator import WorldCatalog, WorldConfig


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"duplicate JSON field: {key}")
        values[key] = value
    return values


def main() -> None:
    parser = argparse.ArgumentParser(prog="worldos-create", argument_default=argparse.SUPPRESS)
    parser.add_argument("--data-dir", type=Path, default=Path("./data"), help="Directory containing WorldOS world databases")
    parser.add_argument("--config", type=Path, help="Read the entire world definition from a JSON file")
    parser.add_argument("--name")
    parser.add_argument(
        "--type",
        dest="world_type",
        choices=("agrarian_town", "modern_community", "island_survival", "mars_colony", "custom"),
    )
    parser.add_argument("--era", choices=("primitive", "agrarian", "industrial", "modern", "future"))
    parser.add_argument("--population", type=int)
    parser.add_argument("--locations", dest="location_count", type=int)
    parser.add_argument("--resources", dest="resource_abundance", type=int)
    parser.add_argument("--stability", dest="social_stability", type=int)
    parser.add_argument("--conflict", dest="conflicts", action="append")
    parser.add_argument("--seed")
    options = vars(parser.parse_args())
    data_dir = options.pop("data_dir")
    path = options.pop("config", None)
    if path is not None and options:
        parser.error("--config can only be combined with --data-dir")
    if path is None and "name" not in options:
        parser.error("provide --name or --config")
    try:
        if path is not None:
            options = json.loads(path.read_bytes(), object_pairs_hook=_unique_fields)
        config = WorldConfig.model_validate(options)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    catalog = WorldCatalog(data_dir, legacy_db_path=data_dir / "world.db")
    world = catalog.create(config)
    print(world.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
