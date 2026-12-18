"""Быстрая локальная проверка инструкций. Не заменяет приемку и тесты продукта."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TESTS = ["node","--test","scripts/check-docs.test.mjs"]


def audit():
    errors = []
    for name in ('AGENTS.md', 'CLAUDE.md', 'docs/AGENT-PROCEDURES.md', '.claude/skills/echo-check/SKILL.md'):
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            errors.append(f'Недоступен {name}')
            continue
        data = path.read_text(encoding='utf-8')
        if name in ('AGENTS.md', 'CLAUDE.md'):
            for link in re.findall(r'\]\(([^)#]+)', data):
                if '://' not in link and not (ROOT / link).exists():
                    errors.append(f'{name}: нет {link}')
    for skill in (ROOT / '.claude/skills').glob('*/SKILL.md'):
        if skill.is_symlink() or skill.parent.is_symlink():
            continue
        fields = skill.read_text(encoding='utf-8').split('---', 2)
        if len(fields) == 3 and not fields[0].strip():
            if (re.search(r'(?mi)^user-invocable:\s*false\s*$', fields[1])
                    and re.search(r'(?mi)^disable-model-invocation:\s*true\s*$', fields[1])):
                errors.append(f'{skill.parent.name}: отключены оба способа вызова')
    return errors


RULE_PATHS = ['AGENTS.md', 'CLAUDE.md', '.claude', 'scripts/agent_check.py',
              'docs/AGENT-PROCEDURES.md']


def rules_changed():
    """True, если в рабочей копии есть незакоммиченная правка инструкций."""
    diff = subprocess.run(['git', 'diff', '--quiet', '--no-ext-diff', 'HEAD', '--', *RULE_PATHS],
                          cwd=ROOT, timeout=4, stderr=subprocess.DEVNULL, check=False)
    return diff.returncode == 1


def stop():
    # Обработчик Stop не должен мешать сессиям, которые не правили инструкции:
    # блокирует (код 2) только найденную ошибку в правке инструкций этой сессии и только один раз.
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict) or event.get('stop_hook_active') is True:
            return 0
        if not rules_changed():
            return 0
        errors = audit()
        if not errors:
            result = subprocess.run(TESTS, cwd=ROOT, timeout=16, check=False,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if result.returncode:
                errors.append('Сбой тестов. Запусти python3 -I scripts/agent_check.py --tests')
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({'systemMessage': f'Проверка инструкций недоступна ({type(exc).__name__})'}))
        return 0
    if not errors:
        return 0
    message = ' / '.join(errors[:4])[:600]
    print(message + '. Исправь причину в своей задаче и повтори проверку.', file=sys.stderr)
    return 2


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--tests', action='store_true')
    mode.add_argument('--stop', action='store_true')
    args = parser.parse_args()
    if args.stop:
        return stop()
    try:
        errors = audit()
        if not errors and args.tests:
            return subprocess.run(TESTS, cwd=ROOT, check=False, timeout=120).returncode
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        errors = [f'Проверка недоступна ({type(exc).__name__})']
    if not errors:
        return 0
    print(' / '.join(errors[:4])[:600] + '. Исправь причину и повтори проверку.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
