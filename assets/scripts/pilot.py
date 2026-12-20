# /// script
# requires-python = ">=3.11"
# ///
"""Configure isolated Gas City model trials and score their offline evidence."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from momograph import pilot_predictions, pilot_profiles, pilot_trials, pilot_usage

STRONG = 'magpie/codex/gpt-6.2-astra'
WORKER = 'magpie/codex/gpt-6.2-sol'


def load(path):
    try:
        with path.open(encoding='utf-8') as stream:
            return json.load(stream)
    except (ValueError, OSError) as exc:
        raise ValueError('cannot read input JSON file') from exc


def inventory(city, profile, directory):
    """Enumerate all rig sessions in a single-trial city, including closed attempts."""
    try:
        rows = json.loads(subprocess.check_output(
            ['gc', '--city', str(city), 'session', 'list', '--state', 'all', '--json']))['sessions']
    except (ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise ValueError('could not read the pilot city session inventory') from exc
    models = profile['role_models']
    rig = profile['rig']
    sessions = {}
    for row in rows:
        template = row.get('template', '')
        if row.get('rig') != rig and not template.startswith(rig + '/'):
            continue
        role = template.removeprefix(rig + '/')
        if role not in models:
            role = 'gc.' + role
        key = row.get('session_key') or ''
        if role not in models or not re.fullmatch(r'[a-fA-F0-9-]{36}', key) or key in sessions:
            raise ValueError('rig session lacks a unique Pi session key or configured pilot role')
        sessions[key] = {'role': role, 'session_id': key, 'expected_model': models[role]}
    if not sessions:
        raise ValueError('no project rig sessions found for this trial')
    for path in directory.resolve(strict=True).rglob('*.jsonl'):
        key = path.stem.rsplit('_', 1)[-1]
        if key in sessions:
            if 'path' in sessions[key]:
                raise ValueError('several Pi transcripts match the same Gas City session')
            sessions[key]['path'] = str(path)
    if any('path' not in session for session in sessions.values()):
        raise ValueError('incomplete Pi inventory; reconcile every rig session with its original transcript')
    return list(sessions.values())


def command(argv=None):
    scope = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    scope.add_argument('--city', type=Path)
    scope.add_argument('--rig')
    selected, rest = scope.parse_known_args(argv)
    parser = argparse.ArgumentParser(prog='gc momotron pilot', description=__doc__)
    verbs = parser.add_subparsers(dest='verb', required=True)
    verbs.add_parser('help', help='show pilot operations')
    profile_help = {'configure': 'pin models in a designated pilot city',
                    'preflight': 'verify role models, worker routes and model availability',
                    'inventory': 'match all project rig sessions to their Pi transcripts'}
    for verb, description in profile_help.items():
        sub = verbs.add_parser(verb, help=description)
        sub.add_argument('--arm', required=True, choices=['strong-only', 'worker-only', 'mixed'])
        sub.add_argument('--strong', default=STRONG)
        sub.add_argument('--worker', default=WORKER)
        if verb == 'inventory':
            sub.add_argument('--transcripts', required=True, type=Path)
    assess = verbs.add_parser('assess', help='compare frozen task predictions with observed outcomes')
    assess.add_argument('--predictions', required=True, type=Path)
    assess.add_argument('--observations', required=True, type=Path)
    verbs.add_parser('usage', help='summarize model and usage evidence').add_argument('--sessions', required=True, type=Path)
    verbs.add_parser('fingerprint', help='identify the preregistered case and protocol').add_argument('--manifest', required=True, type=Path)
    score = verbs.add_parser('score', help='record a single trial and verify its evidence digest')
    score.add_argument('--sessions', required=True, type=Path)
    score.add_argument('--manifest', required=True, type=Path)
    score.add_argument('--evidence', required=True, type=Path, help='independent operator evidence named in the verdict')
    verbs.add_parser('compare', help='aggregate a complete matched trial series').add_argument('receipts', type=Path, nargs='+')
    args = parser.parse_args(rest)
    if args.verb == 'help':
        parser.print_help()
        parser.exit()
    if args.verb in ('configure', 'preflight', 'inventory'):
        city = selected.city or Path(os.environ['GC_CITY_PATH'])
        rig = selected.rig or os.environ.get('GC_RIG')
        if not rig:
            parser.error('specify --rig for this command')
        resolve = pilot_profiles.configure if args.verb == 'configure' else pilot_profiles.preflight
        profile = resolve(city.resolve(strict=True), rig, args.arm, args.strong, args.worker)
        if args.verb == 'inventory':
            return inventory(city, profile, args.transcripts)
        return profile
    if args.verb == 'assess':
        return pilot_predictions.assess(load(args.predictions), load(args.observations))
    if args.verb == 'compare':
        return pilot_trials.compare([load(path) for path in args.receipts])
    if args.verb == 'fingerprint':
        return {'protocol_sha256': pilot_trials.protocol_fingerprint(load(args.manifest))}
    usage = pilot_usage.summarize_sessions(load(args.sessions))
    if args.verb == 'usage':
        return usage
    manifest = load(args.manifest)
    with args.evidence.open('rb') as evidence:
        digest = hashlib.file_digest(evidence, 'sha256').hexdigest()
    if digest != manifest['verdict']['evidence_sha256']:
        raise ValueError('independent evidence differs from the verdict digest')
    return pilot_trials.score(manifest, usage)


if __name__ == '__main__':
    try:
        print(json.dumps(command(), indent=2, sort_keys=True, allow_nan=False))
    except (ValueError, OSError, TypeError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f'pilot: {exc}')
