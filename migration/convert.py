"""Offline conversion into an empty profile, using the installed versions' own vault APIs."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys


def require(ok):
    if not ok:
        raise ValueError("Source, permissions or destination could not be verified")


def modules(folder):
    sys.path.insert(0, str(folder))
    import agent_config, vault, web_access, file_guard
    for m in (vault, web_access, agent_config, file_guard):
        require(Path(m.__file__).resolve().parent == folder)
    return agent_config, vault, web_access, file_guard


def detach(folder):
    sys.path.pop(0)
    for name, module in list(sys.modules.items()):
        path = getattr(module, '__file__', None)
        if path and Path(path).resolve().is_relative_to(folder):
            del sys.modules[name]


def counts(db):
    names = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {t: db.execute('SELECT count(*) FROM "' + t.replace('"','""') + '"').fetchone()[0]
            for t, in names if t not in ('recall_guard_binding', 'eternityx_guard_binding')}


def transfer(source, target, old_code, new_code, *, before=None, copied=None, after=None, origin=None):
    os.umask(0o077)
    require(not target.exists() and not target.is_symlink())
    root = source / 'Recall'
    data = root / 'data'
    require(root.resolve() == root and data.resolve() == data)
    require((data / 'recall.sqlite').is_file())
    require(not any(f.is_symlink() for folder in (data, root/'config', root/'archives', root/'vault')
                    for f in [folder, *folder.rglob('*')]))
    old_agent, old_vault, old_web, old_guard = modules(old_code)
    if before:
        before(data)
    old = old_vault.Vault(source) if (root/'vault').exists() else None
    config = root/'config'
    models = {}
    if (config/'agent.json').exists():
        require(old is not None)
        for provider, ref in old_agent._read(config/'agent.json', old).items():
            old_agent._assistant(old, provider, ref)
            models[old.resolve(ref).stem] = (provider, old_agent._route(provider))
    if old:
        files = sorted(old.directory.glob('*.recallkey'))
        require(set(old.directory.iterdir()) == set(files))
        require({p.name for p in old.private.glob('*.allow')} == {uid+'.model.allow' for uid in models})
        require({p.stem for p in (old.private/'reject').glob('*.reject')} == {p.stem for p in files})
        for f in files:
            old.check(f)
    password = config/old_web.FILE
    if password.exists():
        owner, project = old_web.identity(root)
        state = old_web.read_state(root, owner, project)
    detach(old_code)
    agent, vault, web, guard = modules(new_code)
    target.mkdir(mode=0o700)
    dest = target/'EternityX'
    dest.mkdir()
    (dest/'data').mkdir()
    (dest/'config').mkdir()
    if (root/'archives').exists():
        shutil.copytree(root/'archives', dest/'archives')
    dbfile = dest/'data/eternityx.sqlite'
    for f in data.glob('*.sqlite'):
        require(f.name in ('recall.sqlite','vectors.sqlite'))
        out = dbfile if f.name == 'recall.sqlite' else dest/'data'/f.name
        with closing(sqlite3.connect(f.as_uri()+'?mode=ro', uri=True)) as src, closing(sqlite3.connect(out)) as db:
            src.backup(db)
            require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)])
    if copied:
        copied(root, dest, dbfile)
    refs = {}
    if old:
        new = vault.Vault(target, initialize=True)
        providers = {}
        for f in files:
            meta, value = old._open(f)
            if f.stem in models:
                name, route = models[f.stem]
                require(agent._route(name) == route)
                entry = new.seal(*agent._scope(name), value)
                new.model_binding(entry, *route, allow=True)
                providers[name] = 'eternityx-key://' + entry.stem
                agent._assistant(new, name, providers[name])
            else:
                entry = new.seal(meta['owner'], meta['project'], value, meta['locked'])
                require(new.check(entry) == meta)
            del value
            refs['recall-key://' + f.stem] = 'eternityx-key://' + entry.stem
        require(len(set(refs.values())) == len(files))
        if providers:
            vault.exclusive(dest/'config/agent.json', agent._encoded(new, providers))
        new.guards()

    def resolve(text):
        return re.sub(r'recall-key://[a-f0-9]{32}', lambda m: refs[m.group()], text)

    for f in config.glob('*'):
        if f.name == ".studio-password.lock" and f.stat().st_size == 0:
            continue
        require(f.is_file() and f.suffix == '.json')
        if f.name == 'agent.json':
            continue
        text = resolve(vault.read_private(f).decode())
        if f == password:
            item = json.loads(text)
            if 'digest' in state:
                item['context'] = state['identity']
            item['identity'] = web.binding(owner, project, item.get('context'))
            text = json.dumps(item)
        if f.name == 'http.json' and origin:
            cfg = json.loads(text)
            cfg['studio']['origin'] = origin
            text = json.dumps(cfg)
        vault.exclusive(dest/'config'/f.name, text.encode())
    if password.exists():
        web.read_state(dest, owner, project)
    with closing(sqlite3.connect(dbfile)) as db, db:
        baseline = counts(db)
        db.execute('BEGIN IMMEDIATE')
        if 'studio_accounts' in baseline:
            for col in ('context','identity'):
                db.execute('ALTER TABLE studio_accounts ADD COLUMN '+col+' TEXT NOT NULL DEFAULT ""')
            for user, home in db.execute('SELECT user,home FROM studio_accounts').fetchall():
                ctx = old_web.binding(user,home)
                db.execute('UPDATE studio_accounts SET context=?,identity=? WHERE user=?',
                           (ctx,web.binding(user,home,ctx),user))
        if 'sources' in baseline:
            rows = db.execute("SELECT id,title,body FROM sources WHERE instr(title,'recall-key://') OR instr(body,'recall-key://')").fetchall()
            for uid,title,body in rows:
                db.execute('UPDATE sources SET title=?,body=? WHERE id=?', (resolve(title),resolve(body),uid))
        trigger = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='agent_new_draft'").fetchone()
        if trigger and 'Recall Agent' in trigger[0]:
            db.execute('DROP TRIGGER agent_new_draft')
            db.execute(trigger[0].replace('Recall Agent','EternityX Agent'))
        if after:
            after(db, dest, guard)
        require(counts(db) == baseline)
        require(not db.execute("PRAGMA foreign_key_check").fetchone())
    print(f"Verified {len(baseline)} tables, {len(refs)} vault references and {len(models)} model grants")


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'target', 'new_src'):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    transfer(args.source.resolve(), args.target.absolute(), Path(__file__).resolve().parents[1], args.new_src.resolve())
