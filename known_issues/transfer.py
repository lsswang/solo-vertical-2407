import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def run():
    with TemporaryDirectory() as scratch:
        bundle = Path(scratch) / 'moved'
        shutil.copytree(ROOT / 'hedgebook_demo', bundle)
        receipt = json.loads((bundle / 'receipts/RCPT-0001.json').read_text())
        table = bundle / 'desktop/LESSON-4BEAT/rev-0001/table.json'
        assert receipt['filled_lots'] == 5 and table.is_file()
        report = subprocess.run(
            [sys.executable, '-B', '-m', 'hedgebook.cli', 'audit', 'RCPT-0001', '--root', str(bundle)],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        print('Control: five-lot paper receipt and same-version research table are both in the moved archive.',
              flush=True)
        assert '引用对照表逐项溯源' in report.stdout, (
            'D3_PORTABLE_TABLE: the legitimate local audit could not reopen its packaged versioned table'
        )


if __name__ == '__main__':
    run()
