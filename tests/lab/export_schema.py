"""Generate the offline YAML editor schema or check the bundled output."""

import argparse
import json
from pathlib import Path

from jsonschema import Draft7Validator

from utils.config.schema_export import build_config_schema


_OUTPUT = Path(__file__).resolve().parents[2] / 'conf' / 'config.schema.json'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='verify the checked-in output')
    args = parser.parse_args()
    schema = build_config_schema()
    Draft7Validator.check_schema(schema)
    output = json.dumps(schema, ensure_ascii=False, sort_keys=True, indent=2) + '\n'
    if args.check:
        if not _OUTPUT.is_file() or _OUTPUT.read_text(encoding='utf-8') != output:
            parser.exit(1, 'Run python -B -m tests.lab.export_schema to regenerate conf/config.schema.json.\n')
    else:
        _OUTPUT.write_text(output, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
