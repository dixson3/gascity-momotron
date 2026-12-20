"""Project a reviewed build into a repository-relative OKF plan bundle.

Call under the build's graph lock. Supply plans/index.md from the destination
revision. The publisher may update the two indexes, and must require identical
bytes for any evidence already present at the destination.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import artifacts


_ROOT_INDEX = "plans/index.md"
_VERSION = b"---\nokf_version: '0.2'\n---\n\n"
_START = b"<!-- momograph:plans:start -->"
_END = b"<!-- momograph:plans:end -->"
_FINAL = {
    'implementation_summary': ('implementation-summary.md', 'gc.build.implementation-summary.v1', 'Implementation summary'),
    'review_report': ('review-report.md', 'gc.build.review.v1', 'Implementation review'),
    'final_report': ('factory-run.md', 'gc.build.final-report.v1', 'Final factory run'),
}
_FRONT = re.compile(r'\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)', re.M | re.S)
_LANES = ("implementation", "test-risk")
_REVISION_FILES = {"requirements.md": "requirements_digest", "plan.md": "plan_digest", "graph.md": "digest"}
# Momotron's graph_secrets token families, plus quoted mapping keys, headers,
# credential-bearing URLs and prefixed environment variable names.
_SECRET = re.compile(rb"""(?ix)
    \b(?:gh[pousr]_|github_pat_|sk-)[a-z0-9_-]{20,}
    |\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bxox[baprs]-[a-z0-9-]{10,}
    |-----BEGIN\ [A-Z0-9\ ]*PRIVATE\ KEY(?:\ BLOCK)?-----
    |\b(?:[a-z0-9]+[_-])*(?:api[_-]?key|token|secret(?:[_-]?key)?|password|passwd)
        ["']?[ \t]*[:=][ \t]*["']?(?![\s$<{*\[])[^\s"'<>]{8,}
    |\bauthorization["']?\s*[:=]\s*["']?(?:bearer|basic)\s+[a-z0-9_+/=.~-]{8,}
    |\b[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@
""")


def _checked_path(build, path, metadata_key):
    path = Path(path)
    repo = Path(build.repo)
    if not repo.is_absolute() or path == repo or not path.is_relative_to(repo) or '..' in path.parts:
        raise ValueError("archive input must be inside the rig")
    if any(p.lower() == '.git' or '\\' in p or not p.isprintable() for p in path.relative_to(repo).parts):
        raise ValueError("unsafe archive input path")
    # Build.artifact resolves paths. Also check the original metadata spelling
    # so that an in-rig symlink or traversal cannot disappear in resolve().
    if metadata_key in build.meta and repo / build.meta[metadata_key] != path:
        raise ValueError("archive input path differs from its declared path")
    return path


def _document_path(build, role, path):
    path = _checked_path(build, path, f"gc.build.{role}_path")
    parts = [p.lower() for p in path.relative_to(build.repo).parts]
    if (path.is_relative_to(build.graph) or any(p in ('inbox', 'drafts', '.ssh', '.aws', '.gnupg') for p in parts)
            or parts[-1] in ('draft.md', '.env') or parts[-1].startswith('.env.') or parts[-1].endswith('.lock')):
        raise ValueError(f"invalid {role} document path")
    return path


def _folder(build, root):
    relative = root.relative_to(build.repo)
    parts = relative.parts
    if (len(parts) == 3 and parts[0] == 'plans' and parts[2] == 'build'
            and re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,127}', parts[1]) and parts[1] != 'index.md'):
        return parts[1]
    # Leading underscore reserves a namespace outside the router ID grammar.
    # Relative identity survives moving the checkout and distinguishes two
    # custom roots with the same basename or the same workflow ID.
    identity = json.dumps([relative.as_posix(), build.rig, build.workflow], separators=(',', ':')).encode()
    return '_build-' + hashlib.sha256(identity).hexdigest()


def _journal_files(graph, approved):
    """Copy only the committed, hash-bound prefix that approved() verified."""
    files = {}
    prefix = 'task-graph/journal'
    tip = '0' * 64
    with artifacts._path_directory(graph / 'journal') as journal:
        head, files[f'{prefix}/HEAD'] = artifacts._record(journal, 'HEAD')
        for ordinal in range(1, head['sequence'] + 1):
            name = f'{ordinal:08d}'
            base = f'{prefix}/{name}'
            with artifacts._directory(journal, name, owned=True) as event:
                record, manifest = artifacts._record(event, 'manifest.json')
                if record['sequence'] != ordinal or record['previous'] != tip:
                    raise ValueError('archive journal chain changed')
                files[f'{base}/manifest.json'] = manifest
                tip = artifacts._hash(manifest)
                members = _REVISION_FILES if record['kind'] == 'revision' else {'report.yaml': 'report_digest'}
                for filename, digest_key in members.items():
                    raw = artifacts._read(event, filename, sealed=True)
                    if artifacts._hash(raw) != record[digest_key]:
                        raise ValueError('archive journal member changed')
                    files[f'{base}/{filename}'] = raw
        if tip != head['tip'] or artifacts._read(journal, 'HEAD', sealed=True) != files[f'{prefix}/HEAD']:
            raise ValueError('archive journal HEAD changed')

    def member(source, digest):
        name = Path(source).relative_to(graph.parent).as_posix()
        if name not in files or artifacts._hash(files[name]) != digest:
            raise ValueError('archive journal differs from approved evidence')
        return name

    revision = Path(approved['graph_path']).parent
    names = {filename: member(revision / filename, approved[key]) for filename, key in _REVISION_FILES.items()}
    reviews = {lane: member(review['report_path'], review['report_digest']) for lane, review in approved['reviews'].items()}
    return files, names, reviews


def _payload_bytes(graph):
    # approved() has parsed and validated this single heading and its YAML
    # fence. Slice the original lines to retain comments, ordering and CRLF.
    lines = graph.splitlines(keepends=True)
    heading = next(i for i, line in enumerate(lines) if line.rstrip() == b'## Bead Creation Payload')
    opening = next(i for i in range(heading + 1, len(lines)) if lines[i].strip())
    closing = next(i for i in range(opening + 1, len(lines)) if lines[i].rstrip() == b'```')
    return b''.join(lines[opening + 1:closing])


def _receipts(build, approved):
    provenance = artifacts._input(build.graph / 'provenance.json')
    receipt = artifacts._input(build.graph / 'materialization.json')
    try:
        origin, materialized = json.loads(provenance), json.loads(receipt)
    except (ValueError, RecursionError) as error:
        raise ValueError('invalid JSON in archive provenance or receipt') from error
    if not isinstance(origin, dict):
        raise ValueError('invalid archive provenance')
    expected = {'workflow': build.workflow, 'rig': build.rig, 'pack_commit': origin.get('pack_commit')}
    if (not isinstance(expected['pack_commit'], str) or not expected['pack_commit']
            or any(origin.get(k) != v for k, v in expected.items())):
        raise ValueError('invalid archive provenance')
    expected.update({key: approved[key] for key in ('digest', 'requirements_digest', 'plan_digest')})
    expected.update(convoy_key=approved['convoy']['key'], reviews={
        lane: approved['reviews'][lane]['report_digest'] for lane in _LANES})
    if not isinstance(materialized, dict) or any(materialized.get(k) != v for k, v in expected.items()):
        raise ValueError('materialization receipt differs from approved evidence')
    beads = materialized.get('beads')
    if (not isinstance(beads, dict) or set(beads) != {task['key'] for task in approved['tasks']}
            or not all(isinstance(v, str) and v for v in [*beads.values(), materialized.get('convoy_id')])):
        raise ValueError('invalid materialization receipt bead mapping')
    return {'task-graph/provenance.json': provenance, 'task-graph/materialization.json': receipt}


def _title(documents, fallback):
    candidates, summaries = [], []
    for raw in documents:
        body = raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
        header = _FRONT.match(body)
        if header:
            try:
                candidates.append(artifacts._yaml(header[1]).get('title'))
            except artifacts.ArtifactError:
                pass  # A title is optional. The document can supply its heading.
            body = body[header.end():]
        heading = re.search(r'^#[ \t]+([^\n]+)', body, re.M)
        if heading:
            candidates.append(heading[1])
        summary = re.search(r'^## Summary[ \t]*\n\s*([^\n]+)', body, re.M | re.I)
        if summary:
            summaries.append(summary[1])
    for candidate in [*candidates, *summaries, fallback]:
        if isinstance(candidate, str):
            title = ' '.join(candidate.split()).strip('# ').strip()
            if title and title.lower() not in ('plan', 'implementation plan', 'requirements', 'build requirements'):
                return title[:160]
    return fallback


def _markdown_text(value):
    # Keep generated labels on one line and prevent inline markup or links.
    special = '&<>[]\\*_`~|!'
    return ''.join(f'&#{ord(c)};' if c in special else c for c in ' '.join(value.split()) if c.isprintable())


def _project_index(existing, folder, title, workflow):
    data = _VERSION + b'# Plans\n' if existing is None else existing
    newline = b'\r\n' if b'\r\n' in data else b'\n'
    target = re.compile(rb'^- \[[^\]]*\]\(' + re.escape(folder.encode()) + rb'/index\.md\)')
    entry = f'- [{title}]({folder}/index.md) - {workflow}'.encode()
    lines = data.splitlines(keepends=True)
    start = [i for i, line in enumerate(lines) if line.rstrip(b'\r\n') == _START]
    end = [i for i, line in enumerate(lines) if line.rstrip(b'\r\n') == _END]
    if not start and not end and _START not in data and _END not in data:
        gap = (b'' if not data or data.endswith(b'\n') else newline) + newline
        return data + gap + newline.join((_START, entry, _END, b''))
    if (len(start) != 1 or len(end) != 1 or start[0] >= end[0]
            or data.count(_START) != 1 or data.count(_END) != 1):
        raise ValueError('malformed managed plans index markers')
    same = [line.rstrip(b'\r\n') for line in lines[start[0] + 1:end[0]] if target.match(line)]
    if same:
        if same != [entry]:
            raise ValueError('conflicting entry for the plan folder')
        return data
    lines.insert(end[0], entry + newline)
    return b''.join(lines)


def _final_report(path, workflow, schema):
    raw = artifacts._input(path)
    header = _FRONT.match(artifacts._markdown(raw, 'final report'))
    if not header:
        raise ValueError('missing final report frontmatter')
    try:
        fields = artifacts._yaml(header[1])
    except ValueError:
        raise ValueError('invalid final report frontmatter') from None
    owner = fields.get('workflow')
    if fields.get('schema') != schema or not isinstance(owner, dict) or owner.get('id') != workflow:
        raise ValueError('final report workflow or schema mismatch')
    # Retain upstream outcomes, including a blocked build. Draft evidence has
    # no place in the final archive. The producing stage validates trace/body.
    statuses = ('approved', 'blocked', 'superseded')
    if schema == 'gc.build.review.v1':
        statuses += ('questions', 'changes_required')
    if fields.get('status') not in statuses:
        raise ValueError('invalid final report status')
    return raw


def project(build, phase, existing_index: bytes | None) -> dict[str, bytes]:
    """Return exact approved evidence and discoverable indexes, or raise on drift."""
    if phase not in ('planning', 'final'):
        raise ValueError('invalid archive phase')
    root = _checked_path(build, build.root, 'gc.var.artifact_root')
    if build.graph != root / 'task-graph':
        raise ValueError('invalid task graph directory')
    req = _document_path(build, 'requirements', build.requirements)
    plan = _document_path(build, 'plan', build.plan)
    decomposition = _document_path(build, 'decomposition', build.decomposition)
    if not decomposition.is_relative_to(root):
        raise ValueError('decomposition outside build directory')
    digest = build.meta.get('gc.momotron.revision')
    approved = artifacts.approved(root, digest, req, plan, build.rig, build.workflow)
    files, sources, reviews = _journal_files(build.graph, approved)
    files.update(_receipts(build, approved))
    files['requirements.md'] = files[sources['requirements.md']]
    files['plan.md'] = files[sources['plan.md']]
    files['decomposition.md'] = artifacts._input(decomposition)
    files['decomposition.yaml'] = _payload_bytes(files[sources['graph.md']])

    links = {'requirements.md': 'Approved requirements', 'plan.md': 'Approved implementation plan',
             'decomposition.md': 'Materialized decomposition', 'decomposition.yaml': 'Approved bead creation payload',
             sources['graph.md']: 'Frozen task graph', **{reviews[lane]: f'{lane} graph review' for lane in _LANES},
             'task-graph/journal/': 'Complete frozen revision journal', 'task-graph/provenance.json': 'Build provenance',
             'task-graph/materialization.json': 'Materialization receipt'}
    candidate = build.meta.get('gc.var.pilot_candidate', 'disabled')
    if candidate != 'disabled':
        predictions = artifacts.pilot_predictions(files[sources['graph.md']], approved['tasks'], candidate)
        packet = {'workflow': build.workflow, 'graph_digest': digest, **predictions}
        files['worker-predictions.json'] = (json.dumps(packet, indent=2, sort_keys=True) + '\n').encode()
        links['worker-predictions.json'] = 'Pre-implementation worker predictions'
    paths = {req, plan, decomposition}
    if len(paths) != 3:
        raise ValueError('archive document paths overlap')
    note = build.meta.get('gc.build.plan_review_report_path')
    if note:
        path = _document_path(build, 'plan_review_report', build.repo / note)
        if path in paths:
            raise ValueError('archive document paths overlap')
        paths.add(path)
        files['plan-review-report.md'] = artifacts._input(path)
        links['plan-review-report.md'] = 'Plan readiness review'
    if phase == 'final':
        for key, (filename, schema, label) in _FINAL.items():
            path = _document_path(build, key, build.artifact(key))
            if path in paths:
                raise ValueError('archive document paths overlap')
            paths.add(path)
            files[filename] = _final_report(path, build.workflow, schema)
            links[filename] = label
        # verify_delivery checks this receipt before the final checkpoint. A
        # dangling symlink is an unsafe input, even for an optional member.
        delivery = build.graph / 'delivery.json'
        try:
            delivery.lstat()
        except FileNotFoundError:
            pass
        else:
            files['task-graph/delivery.json'] = artifacts._input(delivery)
            links['task-graph/delivery.json'] = 'Delivery receipt'
    folder = _folder(build, root)
    title = _markdown_text(_title([files['plan.md'], files['requirements.md']], approved['convoy']['title']))
    workflow = _markdown_text(build.workflow)
    index = [f'# {title}', '', f'Workflow {workflow} in {_markdown_text(build.rig)}.', '',
             f'Approved revision {approved["revision"]} (`{digest}`).', '']
    index.extend(f'- [{label}]({path})' for path, label in links.items())
    # Like a yf-plan folder, each feature is a portable bundle in its own right.
    files['index.md'] = _VERSION + ('\n'.join(index) + '\n').encode()
    result = {f'plans/{folder}/{name}': raw for name, raw in files.items()}
    result[_ROOT_INDEX] = _project_index(existing_index, folder, title, workflow)
    for path, raw in result.items():
        if _SECRET.search(raw) or _SECRET.search(path.encode()):
            raise ValueError('possible credential in archive')
        artifacts._markdown(raw, 'archive member')
    return result
