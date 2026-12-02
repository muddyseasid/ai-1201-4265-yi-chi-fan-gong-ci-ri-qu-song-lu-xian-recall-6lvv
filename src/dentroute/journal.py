from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time

from .schema import ContractError, checksum, encode


DDL = '''
CREATE TABLE IF NOT EXISTS heads (id INTEGER PRIMARY KEY CHECK (id=1), revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS releases (
    revision INTEGER PRIMARY KEY, parent INTEGER NOT NULL, restored_from INTEGER,
    reason TEXT NOT NULL, published INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS profiles (
    stage TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL, rows TEXT NOT NULL,
    PRIMARY KEY (stage, revision));
CREATE TABLE IF NOT EXISTS bindings (
    release INTEGER NOT NULL REFERENCES releases(revision), stage TEXT NOT NULL, profile INTEGER NOT NULL,
    PRIMARY KEY (release, stage), FOREIGN KEY (stage, profile) REFERENCES profiles(stage, revision));
CREATE TABLE IF NOT EXISTS postings (
    stage TEXT NOT NULL, profile INTEGER NOT NULL, token TEXT NOT NULL, ref TEXT NOT NULL,
    PRIMARY KEY(stage, profile, token, ref), FOREIGN KEY (stage, profile) REFERENCES profiles(stage, revision));
CREATE TABLE IF NOT EXISTS profile_cells (
    stage TEXT NOT NULL, version INTEGER NOT NULL, ref TEXT NOT NULL, encoded TEXT NOT NULL,
    PRIMARY KEY(stage,version,ref), FOREIGN KEY(stage,version) REFERENCES profiles(stage,revision));
CREATE TABLE IF NOT EXISTS withdrawals (
    ref TEXT PRIMARY KEY, blocked INTEGER NOT NULL CHECK (blocked IN (0, 1)), revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, digest TEXT NOT NULL, receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lookups (
    id INTEGER PRIMARY KEY, actor TEXT NOT NULL, revision INTEGER NOT NULL, thread TEXT,
    clue TEXT, scope TEXT NOT NULL, search_at INTEGER NOT NULL, count INTEGER NOT NULL,
    experiment TEXT, arm TEXT, outcome_epoch TEXT, pickup TEXT);
CREATE INDEX IF NOT EXISTS conversation_latest ON lookups(actor, thread, id DESC);
CREATE TABLE IF NOT EXISTS exposure_routes (
    exposure INTEGER NOT NULL REFERENCES lookups(id) ON DELETE CASCADE,
    route TEXT NOT NULL, PRIMARY KEY(exposure, route));
CREATE TABLE IF NOT EXISTS outcomes (
    exposure INTEGER NOT NULL, route TEXT NOT NULL, signed INTEGER NOT NULL CHECK (signed IN (0, 1)),
    epoch TEXT NOT NULL, reported_at INTEGER NOT NULL,
    PRIMARY KEY(exposure, route),
    FOREIGN KEY(exposure, route) REFERENCES exposure_routes(exposure, route));



INSERT OR IGNORE INTO heads VALUES (1, 0);
INSERT OR IGNORE INTO releases VALUES (0, 0, NULL, 'initial', 0);
'''


class HandoffRegister:
    def __init__(self, filename):
        self.filename = Path(filename)
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(DDL)

    def connect(self):
        db = sqlite3.connect(self.filename, timeout=6, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @contextmanager
    def transaction(self, *, change=False):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE' if change else 'BEGIN')
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    @staticmethod
    def head(db):
        return db.execute('SELECT revision FROM heads WHERE id=1').fetchone()[0]

    @staticmethod
    def read_profiles(db, release):
        records = {}
        joined = db.execute("""
            SELECT p.stage,p.revision,p.digest FROM bindings live
            JOIN profiles p ON live.stage=p.stage AND live.profile=p.revision
            WHERE live.release=? ORDER BY p.stage
        """, [release])
        for stage, version, signature in joined:
            rows = db.execute('SELECT encoded FROM profile_cells WHERE stage=? AND version=? ORDER BY ref', [stage,version])
            records[stage] = version, signature, [json.loads(encoded) for encoded, in rows]
        return records

    @staticmethod
    def find_refs(db, stage, profile, clinic_terms):
        statement = 'SELECT ref FROM postings WHERE token=? AND stage=? AND profile=?'
        result = set()
        for term in clinic_terms:
            result.update(ref for ref, in db.execute(statement, [term,stage,profile]))
        return result

    @staticmethod
    def withdrawal_refs(db):
        listed = db.execute('SELECT ref, blocked FROM withdrawals')
        return {ref for ref,status in listed if status}

    @staticmethod
    def load_replay(db, command_id, digest):
        matches = tuple(db.execute('SELECT digest,receipt FROM commands WHERE command_id=?', (command_id,)))
        for saved, reference in matches:
            if saved != digest:
                raise ContractError('command_conflict', command_id)
            return json.loads(reference)
        return None

    @staticmethod
    def build_profile(db, stage, revision, before, rows, index):
        profile, old = before
        digest = checksum(rows)
        db.execute('INSERT INTO profiles(stage, revision, digest, rows) VALUES (?,?,?,?)', (stage,revision,digest,'[]'))
        if not rows:
            return digest
        previous = {row['ref']: row for row in old}
        delta = []
        for row in rows:
            identifier = row['ref']
            same = previous.get(identifier) == row
            db.execute('INSERT INTO profile_cells VALUES(?,?,?,?)', (stage, revision, identifier, encode(row)))
            if index and same:
                db.execute("""
                    INSERT INTO postings SELECT stage, ?, token, ref FROM postings
                    WHERE stage=? AND profile=? AND ref=?
                """,(revision,stage,profile,identifier))
            elif index:
                delta.append(row)
        if index:
            db.executemany('INSERT INTO postings VALUES(?,?,?,?)', ((stage,revision,term,ref) for ref,term in index(delta)))
        return digest

    @staticmethod
    def commit_release(db, revision, preceding_handoff, base, reason, bindings, withdrawals):
        fact = {'new':revision,'parent':preceding_handoff,'source':base,'why':reason,'timestamp':int(time.time())}
        db.execute('INSERT INTO releases VALUES (:new,:parent,:source,:why,:timestamp)',fact)
        for name, profile in bindings.items():
            db.execute('INSERT INTO bindings(release,stage,profile) VALUES (:release,:name,:profile)',
                       dict(release=revision,name=name,profile=profile))
        for ref, block in sorted(withdrawals.items()):
            db.execute('INSERT OR REPLACE INTO withdrawals(ref,blocked,revision) VALUES (?,?,?)',[ref,int(block),revision])
        if db.execute('UPDATE heads SET revision=? WHERE id=1 AND revision=?',[revision,preceding_handoff]).rowcount != 1:
            raise ContractError('revision_conflict', 'head changed while preparing the snapshot')

    @staticmethod
    def remembered(db, demand):
        if not demand.thread:
            return {}
        row = db.execute('''SELECT clue, scope, search_at FROM lookups
                            WHERE actor=? AND thread=? AND scope=? AND search_at <= ?
                            ORDER BY search_at DESC, id DESC LIMIT 1''',
                         (demand.actor, demand.thread, demand.scope, demand.at)).fetchone()
        return dict(row) if row else {}



    @staticmethod
    def record_lookup(db, demand, revision, clue, results, allocation, routes=()):
        experiment, arm, epoch = allocation or (None, None, None)
        pickup = demand.custody_details.get('pickup_from')
        cursor = db.execute('''INSERT INTO lookups(actor, revision, thread, clue, scope, search_at, count,
                                                   experiment, arm, outcome_epoch, pickup) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                            (demand.actor, revision, demand.thread, clue if demand.thread else None, demand.scope,
                             demand.at, results, experiment, arm, epoch, pickup))
        identity = cursor.lastrowid
        # Only the routes printed on this receipt are eligible for a signed outcome.
        db.executemany('INSERT OR IGNORE INTO exposure_routes(exposure, route) VALUES (?,?)',
                       [(identity, route) for route in routes])
        return identity

    @staticmethod
    def epoch_of(db, receipt):
        row = db.execute('SELECT outcome_epoch FROM lookups WHERE id=?', (receipt,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def trial_history(db, pickup, epoch):
        '''Signed samples from this batch, grouped by arm then route.'''
        pickup_samples = {}
        site_samples = {}
        for arm, route, signed in db.execute('''
                SELECT l.arm, o.route, o.signed FROM outcomes o
                JOIN lookups l ON l.id=o.exposure WHERE o.epoch=?''', (epoch,)):
            arm = arm or 'control'
            site_samples.setdefault(arm, {}).setdefault(route, {'signed': 0, 'total': 0})
            sample = site_samples[arm][route]
            sample['signed'] += signed
            sample['total'] += 1
        if pickup:
            for arm, route, signed in db.execute('''
                    SELECT l.arm, o.route, o.signed FROM outcomes o
                    JOIN lookups l ON l.id=o.exposure
                    WHERE o.epoch=? AND l.pickup IS NOT NULL AND l.pickup=?''', (epoch, pickup)):
                arm = arm or 'control'
                pickup_samples.setdefault(arm, {}).setdefault(route, {'signed': 0, 'total': 0})
                sample = pickup_samples[arm][route]
                sample['signed'] += signed
                sample['total'] += 1
        return {'pickup': pickup_samples, 'site': site_samples, 'exposures': {}}

    @staticmethod
    def batch_exposures(db, pickup, epoch):
        '''Receipts in this batch that actually offered routes to the pickup.'''
        counted = {}
        for arm, receipts in db.execute('''SELECT arm, count(*) FROM lookups
                                           WHERE outcome_epoch=? AND pickup IS NOT NULL AND pickup=?
                                             AND count > 0 AND arm IS NOT NULL
                                           GROUP BY arm''', (epoch, pickup)):
            counted[arm or 'control'] = receipts
        return counted

    @staticmethod
    def pending_exposure(db, actor, receipt, scope):
        '''A stored lookup receipt; the reporting actor may differ from the requester.'''
        if type(receipt) is not int or receipt < 1:
            return None
        row = db.execute('SELECT * FROM lookups WHERE id=?', (receipt,)).fetchone()
        if row is None:
            return None
        if scope is not None and row['scope'] != scope:
            return None
        return row

    @staticmethod
    def receipt_routes(db, receipt):
        return {route for route, in db.execute('SELECT route FROM exposure_routes WHERE exposure=?', (receipt,))}

    @staticmethod
    def record_outcomes(db, receipt, epoch, visible, reports, at):
        '''Store one signed outcome per (receipt, route).

        A route must already appear on the stored receipt; routes that were
        never printed on it are ignored and reported back.  Retrying the same
        receipt and route keeps the first result and is reported as replayed;
        a different result for an already-recorded route is a conflict.  The
        epoch is the one snapshotted on the lookup, so a report that arrives
        after a later publication still lands in the batch that produced it.
        '''
        recorded, replayed, ignored = {}, 0, []
        for route, signed in reports.items():
            if route not in visible:
                ignored.append(route)
                continue
            prior = db.execute('SELECT signed FROM outcomes WHERE exposure=? AND route=?',
                               (receipt, route)).fetchone()
            if prior is not None:
                if bool(prior[0]) != signed:
                    raise ContractError('feedback_conflict', route)
                replayed += 1
                continue
            db.execute('''INSERT INTO outcomes(exposure, route, signed, epoch, reported_at)
                          VALUES (?,?,?,?,?)''', (receipt, route, int(signed), epoch, at))
            recorded[route] = signed
        return {'recorded': recorded, 'replayed': replayed, 'ignored': ignored}
