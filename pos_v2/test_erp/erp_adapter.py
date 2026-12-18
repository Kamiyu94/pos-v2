"""Isolated TEST ERP posting adapter. Never opens the existing ERP database.

Uses its own application-id, explicitly registered sources/mappings, preview token,
source-event effect links, contextual money checks, and Ed25519 receipts.
"""
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import sqlite3

from ..contracts import DomainError, canonical, digest, parse_json
from ..exchange import SourceInbox, MONEY_EFFECTS, STATUS_EVENTS, check_basic_effects, validate_package, sign_receipt
from .pricing import Portion,calculate
from ..db import now, uid
from .posting import Posting


class ERPAdapter(Posting, SourceInbox):
    APPLICATION_ID=0x50444552

    def __init__(self,path,private_key):
        super().__init__(path,environment='test')
        self.key=private_key
        with closing(self._connect()) as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS posting_context(source TEXT NOT NULL,kind TEXT NOT NULL,id TEXT NOT NULL,data_json TEXT NOT NULL,PRIMARY KEY(source,kind,id));
              CREATE TABLE IF NOT EXISTS signing_key_binding(id INTEGER PRIMARY KEY CHECK(id=1),fingerprint TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS payment_context(source TEXT NOT NULL,order_id TEXT NOT NULL,payment_id TEXT NOT NULL,PRIMARY KEY(source,order_id));
              CREATE TABLE IF NOT EXISTS adapter_settings(id INTEGER PRIMARY KEY CHECK(id=1),instance_id TEXT NOT NULL,key_id TEXT NOT NULL,revision INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS allowed_sources(instance TEXT PRIMARY KEY,store TEXT NOT NULL,cutover_date TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS mappings(source TEXT NOT NULL,source_id TEXT NOT NULL,version TEXT NOT NULL,target_id TEXT NOT NULL,unit TEXT,PRIMARY KEY(source,source_id,version));
              CREATE TABLE IF NOT EXISTS locked_dates(business_date TEXT PRIMARY KEY);
              CREATE TABLE IF NOT EXISTS posting_links(source TEXT NOT NULL,event_id TEXT NOT NULL,effect_kind TEXT NOT NULL,target_id TEXT NOT NULL,amount_minor INTEGER,quantity TEXT,unit TEXT,business_date TEXT NOT NULL,actor_id TEXT NOT NULL,PRIMARY KEY(source,event_id,effect_kind));
              CREATE TABLE IF NOT EXISTS sale_context(source TEXT NOT NULL,order_id TEXT NOT NULL,due_minor INTEGER NOT NULL,received_minor INTEGER NOT NULL,delivered_minor INTEGER NOT NULL,reserved_minor INTEGER NOT NULL,PRIMARY KEY(source,order_id));
              CREATE TABLE IF NOT EXISTS refund_context(source TEXT NOT NULL,refund_id TEXT NOT NULL,order_id TEXT NOT NULL,amount_minor INTEGER NOT NULL,delivered INTEGER NOT NULL,PRIMARY KEY(source,refund_id));
              CREATE TABLE IF NOT EXISTS adapter_receipts(batch TEXT PRIMARY KEY,manifest_hash TEXT NOT NULL,receipt TEXT NOT NULL);
            ''')
            fingerprint=sha256(self.key.public_key().public_bytes_raw()).hexdigest()
            bound=db.execute('SELECT fingerprint FROM signing_key_binding WHERE id=1').fetchone()
            if bound and bound[0]!=fingerprint: raise DomainError('ERP_SIGNING_KEY_CHANGED')
            db.execute('INSERT OR IGNORE INTO signing_key_binding VALUES (1,?)',(fingerprint,))
            db.execute('INSERT OR IGNORE INTO adapter_settings VALUES (1,?,?,1)',(uid(),uid()))

    def configure_test_source(self,store,catalog,*,cutover_date):
        """Only called by the explicit local test initializer, never from a received file."""
        if store['environment']!='test': raise DomainError('TEST_ONLY')
        datetime.strptime(cutover_date,'%Y-%m-%d')
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO allowed_sources VALUES (?,?,?) ON CONFLICT(instance) DO UPDATE SET cutover_date=excluded.cutover_date',
                       (store['source_instance_id'],store['id'],cutover_date))
            for item in catalog['items']:
                db.execute('INSERT OR IGNORE INTO mappings VALUES (?,?,?,?,NULL)',
                           (store['source_instance_id'],item['sku_id'],item['version_id'],uid()))
                for fact in item['operating_quantities']:
                    db.execute('INSERT OR IGNORE INTO mappings VALUES (?,?,?,?,?)',
                               (store['source_instance_id'],fact['ingredient_id'],'ingredient',uid(),fact['unit']))
            for a in catalog['addons']:
                db.execute('INSERT OR IGNORE INTO mappings VALUES (?,?,?,?,?)',
                           (store['source_instance_id'],a['ingredient_id'],'ingredient',uid(),a['unit']))
            db.execute('UPDATE adapter_settings SET revision=revision+1')
            db.execute('COMMIT')

    def identity(self):
        with closing(self._connect()) as db:
            return dict(db.execute('SELECT * FROM adapter_settings').fetchone())

    def fingerprint(self,db,pack):
        return digest({'manifest':pack['manifest_sha256'],
                       'settings':[list(r) for r in db.execute('SELECT * FROM adapter_settings')],
                       'sources':[list(r) for r in db.execute('SELECT * FROM sources ORDER BY instance')],
                       'mappings':[list(r) for r in db.execute('SELECT * FROM mappings ORDER BY source,source_id,version')],
                       'locked_dates':[r[0] for r in db.execute('SELECT * FROM locked_dates ORDER BY business_date')],
                       'links':db.execute('SELECT COUNT(*) FROM posting_links').fetchone()[0]})

    def inspect(self,db,pack):
        m=pack['manifest']; source=m['source_instance_id']
        registered=db.execute('SELECT * FROM allowed_sources WHERE instance=?',(source,)).fetchone()
        if m['environment']!='test' or not registered or registered['store']!=m['store_id']:
            raise DomainError('SOURCE_NOT_APPROVED')
        if m['package_type']=='provisional': raise DomainError('PROVISIONAL_PREVIEW_ONLY')
        prior=db.execute('SELECT * FROM sources WHERE instance=?',(source,)).fetchone()
        through=prior['through_seq'] if prior else 0
        if m['sequence_from_exclusive']>through: raise DomainError('SOURCE_SEQUENCE_GAP')
        created=duplicate=0
        for event in pack['data']['events']:
            old=db.execute('SELECT * FROM received WHERE source=? AND id=?',(source,event['event_id'])).fetchone()
            if old:
                if old['body_hash']!=event['body_sha256'] or old['seq']!=event['event_seq']:
                    raise DomainError('EVENT_CONTENT_CONFLICT')
                duplicate+=1
            else:
                if event['event_seq']!=through+1: raise DomainError('SOURCE_SEQUENCE_GAP')
                created+=1; through+=1
            if event['event_type'] in {'order_placed','order_revised'}:
                for item in event['payload']['order']['items']:
                    if not db.execute('SELECT 1 FROM mappings WHERE source=? AND source_id=? AND version=?',
                                      (source,item['sku_id'],item['catalog_version_id'])).fetchone():
                        raise DomainError('SKU_MAPPING_REQUIRED')
            if event['event_type']=='consumption_recorded':
                for fact in event['payload']['facts']:
                    mapping=db.execute("SELECT * FROM mappings WHERE source=? AND source_id=? AND version='ingredient'",(source,fact['ingredient_id'])).fetchone()
                    if not mapping or mapping['unit']!=fact['unit']: raise DomainError('INGREDIENT_MAPPING_REQUIRED')
        return created,duplicate,through,registered

    def process(self,db,pack):
        created,duplicate,through,registered=self.inspect(db,pack)
        source=pack['manifest']['source_instance_id']; results=[]
        totals={k:0 for k in MONEY_EFFECTS}
        for event in pack['data']['events']:
            old=db.execute('SELECT * FROM received WHERE source=? AND id=?',(source,event['event_id'])).fetchone()
            if old:
                results.append(dict(event_id=event['event_id'],event_seq=event['event_seq'],status='duplicate',
                                    erp_target_ids=[r[0] for r in db.execute('SELECT target_id FROM posting_links WHERE source=? AND event_id=?',(source,event['event_id']))],
                                    financial_state=old['finance_state'],inventory_state=old['inventory_state'],reason_code=None))
                continue
            kind,p=event['event_type'],event['payload']
            finance='not_applicable';inventory='not_applicable';reason=None;targets=[]
            self.derive(db,event,pack)
            checked=True
            if kind=='consumption_recorded':
                if any(event['effects'][k] for k in MONEY_EFFECTS): raise DomainError('EVENT_EFFECT_MISMATCH')
                for fact in p['facts']:
                    self.check_quantity(fact)
                inventory='pending'
                if event['business_date']<registered['cutover_date']:
                    inventory='not_applicable';reason='HISTORICAL_NO_DEDUCTION'
                elif p['facts'] and all(f['kind']=='measured' for f in p['facts']):
                    inventory='posted'
                    target=uid();targets.append(target)
                    previous={}
                    if p['kind']=='adjustment':
                        prior=self.meta(db,source,'consumption',p['prior_consumption_id'])
                        posted=db.execute('SELECT inventory_state FROM received WHERE source=? AND id=?',(source,prior['event_id'])).fetchone()
                        if posted and posted[0]=='posted':
                            previous=self.measured_totals(prior['facts'])
                        elif posted and posted[0]=='pending':db.execute("UPDATE received SET inventory_state='not_applicable' WHERE source=? AND id=?",(source,prior['event_id']))
                    fresh=self.measured_totals(p['facts'])
                    for i,ingredient in enumerate(sorted(set(fresh)|set(previous))):
                        unit=fresh.get(ingredient,previous.get(ingredient))[0]
                        if ingredient in previous and ingredient in fresh and previous[ingredient][0]!=fresh[ingredient][0]:raise DomainError('INGREDIENT_UNIT_MISMATCH')
                        delta=previous.get(ingredient,(unit,Decimal(0)))[1]-fresh.get(ingredient,(unit,Decimal(0)))[1]
                        db.execute('INSERT INTO posting_links VALUES (?,?,?,?,NULL,?,?,?,?)',
                                   (source,event['event_id'],'inventory:'+str(i),target,format(delta,'f'),unit,event['business_date'],event['actor_id']))
                else:
                    reason='QUANTITY_REQUIRES_REVIEW'
            if not checked:
                finance='pending';reason=reason or 'CONTEXT_ADAPTER_REQUIRED'
            elif any(event['effects'][k] for k in MONEY_EFFECTS):
                # Both original sale date and cash occurrence date are respected.
                affected={event['business_date']}
                if event['cash_business_date']: affected.add(event['cash_business_date'])
                if any(db.execute('SELECT 1 FROM locked_dates WHERE business_date=?',(d,)).fetchone() for d in affected):
                    finance='pending';reason='ERP_PERIOD_LOCKED'
                else:
                    finance='posted'
                    for field in MONEY_EFFECTS:
                        amount=event['effects'][field]
                        if not amount: continue
                        target=uid();targets.append(target)
                        posting_date=(event['cash_business_date'] or event['business_date']) if field in {'cash_delta_minor','bank_delta_minor'} else event['business_date']
                        db.execute('INSERT INTO posting_links VALUES (?,?,?,?,?,NULL,NULL,?,?)',
                                   (source,event['event_id'],field,target,amount,posting_date,event['actor_id']))
                        totals[field]+=amount
            db.execute('INSERT INTO received VALUES (?,?,?,?,?,?,?)',
                       (source,event['event_id'],event['event_seq'],event['body_sha256'],canonical(event).decode(),finance,inventory))
            results.append(dict(event_id=event['event_id'],event_seq=event['event_seq'],status='pending' if 'pending' in {finance,inventory} else 'created',
                                erp_target_ids=targets,financial_state=finance,inventory_state=inventory,reason_code=reason))
        return results,totals,through

    @staticmethod
    def measured_totals(facts):
        totals={}
        for fact in facts:
            ident=fact['ingredient_id'];unit=fact['unit'];old=totals.get(ident,(unit,Decimal(0)))
            if old[0]!=unit:raise DomainError('INGREDIENT_UNIT_MISMATCH')
            totals[ident]=(unit,old[1]+Decimal(fact['actual']))
        return totals

    @staticmethod
    def check_quantity(f):
        kind=f['kind'];a=f['actual'];lo=f['minimum'];hi=f['maximum']
        if kind in {'measured','theoretical'}:
            valid=a is not None and lo is None and hi is None
        elif kind=='range':
            valid=a is None and lo is not None and hi is not None and Decimal(lo)<=Decimal(hi)
        else: valid=a is lo is hi is None
        if not valid or not f['basis'].strip(): raise DomainError('QUANTITY_FACT_INVALID')

    def preview(self,raw):
        pack=validate_package(raw)
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            fingerprint=self.fingerprint(db,pack)
            try:
                rows,totals,through=self.process(db,pack)
                return dict(fingerprint=fingerprint,manifest_sha256=pack['manifest_sha256'],environment='test',
                            created=sum(r['status']=='created' for r in rows),duplicate=sum(r['status']=='duplicate' for r in rows),
                            pending=sum(r['status']=='pending' for r in rows),through_seq=through,totals=totals,results=rows)
            finally: db.execute('ROLLBACK')

    def commit(self,raw,fingerprint):
        pack=validate_package(raw);m=pack['manifest']
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                old=db.execute('SELECT * FROM adapter_receipts WHERE batch=?',(m['export_batch_id'],)).fetchone()
                if old:
                    if old['manifest_hash']!=pack['manifest_sha256']: raise DomainError('BATCH_CONTENT_CONFLICT')
                    db.execute('COMMIT');return parse_json(old['receipt'])
                if self.fingerprint(db,pack)!=fingerprint: raise DomainError('PREVIEW_STALE')
                rows,totals,through=self.process(db,pack)
                identity=db.execute('SELECT * FROM adapter_settings').fetchone()
                overall=lambda field:'pending' if any(r[field]=='pending' for r in rows) else ('posted' if any(r[field]=='posted' for r in rows) else 'not_applicable')
                receipt=dict(schema_version='peiding-pos-receipt/1.0',source_instance_id=m['source_instance_id'],export_batch_id=m['export_batch_id'],
                             package_manifest_sha256=pack['manifest_sha256'],erp_import_batch_id=uid(),erp_instance_id=identity['instance_id'],committed_at=now(),
                             received_through_seq=through,financial_state=overall('financial_state'),inventory_state=overall('inventory_state'),results=rows,
                             created_count=sum(r['status']=='created' for r in rows),duplicate_count=sum(r['status']=='duplicate' for r in rows),
                             pending_count=sum(r['status']=='pending' for r in rows),signature_key_id=identity['key_id'])
                receipt=sign_receipt(receipt,self.key);self.contracts.validate('receipt',receipt)
                db.execute('INSERT INTO sources VALUES (?,?,?,?) ON CONFLICT(instance) DO UPDATE SET through_seq=excluded.through_seq',
                           (m['source_instance_id'],m['store_id'],'test',through))
                db.execute('INSERT INTO adapter_receipts VALUES (?,?,?)',(m['export_batch_id'],pack['manifest_sha256'],canonical(receipt).decode()))
                db.execute('COMMIT')
                return receipt
            except BaseException:
                if db.in_transaction: db.execute('ROLLBACK')
                raise

    def totals(self):
        with closing(self._connect()) as db:
            return {field:db.execute('SELECT COALESCE(SUM(amount_minor),0) FROM posting_links WHERE effect_kind=?',(field,)).fetchone()[0] for field in MONEY_EFFECTS}

    def retry_pending(self,actor,reason):
        """Retry validated finance after an administrator has separately unlocked a TEST period.
        Inventory requires new measured source facts; it cannot be fabricated by this operation.
        Reissue signed receipts against the exact original packages after state changes.
        """
        from .domain import reason as require_reason
        require_reason(reason)
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE');posted=0
            for row in db.execute("SELECT * FROM received WHERE finance_state='pending' ORDER BY source,seq").fetchall():
                e=parse_json(row['body']);dates={e['business_date']}
                if e['cash_business_date']:dates.add(e['cash_business_date'])
                if any(db.execute('SELECT 1 FROM locked_dates WHERE business_date=?',(d,)).fetchone() for d in dates):continue
                for field in MONEY_EFFECTS:
                    amount=e['effects'][field]
                    if not amount:continue
                    date=(e['cash_business_date'] or e['business_date']) if field in {'cash_delta_minor','bank_delta_minor'} else e['business_date']
                    db.execute('INSERT OR IGNORE INTO posting_links VALUES (?,?,?,?,?,NULL,NULL,?,?)',(row['source'],row['id'],field,uid(),amount,date,actor))
                db.execute("UPDATE received SET finance_state='posted' WHERE source=? AND id=?",(row['source'],row['id']));posted+=1
            receipts=[]
            for stored in db.execute('SELECT * FROM adapter_receipts').fetchall():
                receipt=parse_json(stored['receipt']);rows=receipt['results']
                for result in rows:
                    current=db.execute('SELECT finance_state,inventory_state FROM received WHERE source=? AND id=?',(receipt['source_instance_id'],result['event_id'])).fetchone()
                    result.update(financial_state=current[0],inventory_state=current[1],erp_target_ids=list(dict.fromkeys(r[0] for r in db.execute('SELECT target_id FROM posting_links WHERE source=? AND event_id=?',(receipt['source_instance_id'],result['event_id'])))))
                    if 'pending' not in current:result.update(status='created' if result['status']=='pending' else result['status'],reason_code=None)
                for field in ['financial_state','inventory_state']:
                    receipt[field]='pending' if any(r[field]=='pending' for r in rows) else 'posted' if any(r[field]=='posted' for r in rows) else 'not_applicable'
                for status,field in [('created','created_count'),('duplicate','duplicate_count'),('pending','pending_count')]:receipt[field]=sum(r['status']==status for r in rows)
                receipt['committed_at']=now();receipt.pop('signature',None);receipt=sign_receipt(receipt,self.key);self.contracts.validate('receipt',receipt)
                db.execute('UPDATE adapter_receipts SET receipt=? WHERE batch=?',(canonical(receipt).decode(),stored['batch']));receipts.append(receipt)
            db.execute('UPDATE adapter_settings SET revision=revision+1');db.execute('COMMIT')
            return dict(financial_events_posted=posted,receipts=receipts,inventory_policy='new_measured_source_adjustment_required')
