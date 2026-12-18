"""Contextual derivation of every POS event's financial effects before ERP posting."""
from copy import deepcopy
from ..contracts import DomainError,parse_json,canonical
from .domain import effects,count_total,quantity
from .pricing import Portion,calculate
from ..exchange import MONEY_EFFECTS,STATUS_EVENTS


class Posting:
    def meta(self,db,source,kind,ident,default=None):
        r=db.execute('SELECT data_json FROM posting_context WHERE source=? AND kind=? AND id=?',(source,kind,ident)).fetchone();return parse_json(r[0]) if r else default
    def putmeta(self,db,source,kind,ident,value):db.execute('INSERT INTO posting_context VALUES (?,?,?,?) ON CONFLICT(source,kind,id) DO UPDATE SET data_json=excluded.data_json',(source,kind,ident,canonical(value).decode()))
    def context(self,db,source,ident):return db.execute('SELECT * FROM sale_context WHERE source=? AND order_id=?',(source,ident)).fetchone()
    def set_due(self,db,source,ident,due):db.execute('UPDATE sale_context SET due_minor=? WHERE source=? AND order_id=?',(due,source,ident))

    def check_order_price(self,order,pack):
        campaign=order['campaign_version_id'];snapshots={x['version_id']:x['rules'] for x in pack['data']['campaign_snapshots']}
        if campaign and campaign not in snapshots:raise DomainError('CAMPAIGN_SNAPSHOT_REQUIRED')
        calc=calculate([Portion(i['item_instance_id'],i['sku_id'],i['base_minor'],i['position'],sum(a['count']*a['unit_price_minor'] for a in i['addons']),i['promotion_selection']) for i in order['items'] if not i['cancelled']],snapshots[campaign]['rules'] if campaign else [])
        if any(order[k]!=calc[k] for k in ['gross_minor','discount_minor','due_minor']):raise DomainError('PRICE_RECOMPUTATION_MISMATCH')
        lines={i['item_id']:i for i in calc['lines']}
        if any(i['discount_minor']!=lines[i['item_instance_id']]['discount_minor'] or i['gift']!=lines[i['item_instance_id']]['gift'] for i in order['items'] if not i['cancelled']):raise DomainError('PRICE_RECOMPUTATION_MISMATCH')

    def derive(self,db,event,pack):
        source=event['source_instance_id'];kind=event['event_type'];p=event['payload'];expected=effects();oid=p.get('order_id',event['entity_id']);ctx=self.context(db,source,oid)
        if kind=='order_placed':
            order=p['order'];self.check_order_price(order,pack)
            if order['order_id']!=event['entity_id'] or order['state']=='paid_exception':raise DomainError('ORDER_CONTEXT_INVALID')
            if ctx and self.meta(db,source,'recognized',oid,False):raise DomainError('ORDER_PLACED_TWICE')
            if not ctx:db.execute('INSERT INTO sale_context VALUES (?,?,?,0,0,0)',(source,oid,order['due_minor']))
            else:self.set_due(db,source,oid,order['due_minor'])
            self.putmeta(db,source,'recognized',oid,True);self.putmeta(db,source,'order',oid,order);expected['revenue_delta_minor']=order['due_minor']
        elif kind=='order_revised':
            order=p['order'];self.check_order_price(order,pack)
            if not ctx or order['order_id']!=oid or ctx['reserved_minor']:raise DomainError('REVISION_CONTEXT_INVALID')
            expected['revenue_delta_minor']=order['due_minor']-ctx['due_minor'];self.set_due(db,source,oid,order['due_minor']);self.putmeta(db,source,'order',oid,order);self.putmeta(db,source,'recognized',oid,True)
        elif kind=='payment_confirmed':
            m=p['movement'];amount=m['amount_minor']
            if m['direction']!='in' or m['account'] not in {'cash','bank'} or m['purpose']!='sale':raise DomainError('PAYMENT_INVALID')
            if m['account']=='cash' and (p['tendered_minor'] is None or p['change_minor'] is None or p['tendered_minor']-p['change_minor']!=amount):raise DomainError('CASH_CHANGE_MISMATCH')
            if m['account']=='bank' and (not p['bank_observed_at'] or not p['bank_suffix']):raise DomainError('BANK_CONFIRMATION_MISSING')
            if p['payment_state']=='paid_exception' and not ctx:
                db.execute('INSERT INTO sale_context VALUES (?,?,0,0,0,0)',(source,oid));ctx=self.context(db,source,oid)
            if not ctx or ctx['reserved_minor']:raise DomainError('PAYMENT_CONTEXT_INVALID')
            method=self.meta(db,source,'payment_method',oid)
            expected_gap=ctx['due_minor']+ctx['delivered_minor']-ctx['received_minor']
            if p['payment_state']!='paid_exception' and (expected_gap!=amount or (amount==0 and db.execute('SELECT 1 FROM payment_context WHERE source=? AND order_id=?',(source,oid)).fetchone())):raise DomainError('PAYMENT_CONTEXT_INVALID')
            if method and method!=m['account']:raise DomainError('MIXED_PAYMENT_FORBIDDEN')
            self.putmeta(db,source,'payment_method',oid,m['account']);self.putmeta(db,source,'payment',p['payment_id'],dict(order_id=oid,amount_minor=amount,method=m['account'],active=True))
            db.execute('INSERT OR IGNORE INTO payment_context VALUES (?,?,?)',(source,oid,p['payment_id']));db.execute('UPDATE sale_context SET received_minor=received_minor+? WHERE source=? AND order_id=?',(amount,source,oid));expected[m['account']+'_delta_minor']=amount
        elif kind=='payment_corrected':
            original=self.meta(db,source,'payment',p['original_payment_id'])
            if not original or not original['active'] or original['order_id']!=oid:raise DomainError('PAYMENT_CORRECTION_CONTEXT_INVALID')
            m=p['movement']
            if m:
                if m['account']!=original['method'] or m['direction']!='out' or m['amount_minor']!=original['amount_minor']:raise DomainError('PAYMENT_CORRECTION_MISMATCH')
                expected[m['account']+'_delta_minor']=-m['amount_minor'];db.execute('UPDATE sale_context SET received_minor=received_minor-? WHERE source=? AND order_id=?',(m['amount_minor'],source,oid))
                self.putmeta(db,source,'payment_method',oid,None)
            original['active']=False;self.putmeta(db,source,'payment',p['original_payment_id'],original)
            if not m and p['replacement_payment_id']:self.putmeta(db,source,'payment',p['replacement_payment_id'],dict(original,active=True))
        elif kind in {'refund_approved','order_cancelled'}:
            c=p['calculation'];refund=c['refund_minor'];delta=c['remaining_due_minor']-c['prior_due_minor']
            if not ctx:
                if kind!='order_cancelled' or c['confirmed_receipts_minor'] or refund:raise DomainError('REFUND_CONTEXT_INVALID')
                delta=0
            else:
                if (c['confirmed_receipts_minor'],c['delivered_refunds_minor'],c['reserved_refunds_minor'],c['prior_due_minor'])!=(ctx['received_minor'],ctx['delivered_minor'],ctx['reserved_minor'],ctx['due_minor']):raise DomainError('REFUND_CONTEXT_INVALID')
                if ctx['reserved_minor'] or c['extra_due_minor'] or refund!=ctx['received_minor']-ctx['delivered_minor']-c['remaining_due_minor'] or refund<0:raise DomainError('REFUND_CALCULATION_MISMATCH')
                db.execute('UPDATE sale_context SET due_minor=?,reserved_minor=? WHERE source=? AND order_id=?',(c['remaining_due_minor'],refund,source,oid))
            if kind=='refund_approved' and (not refund or event['authorized_by_id'] is None):raise DomainError('REFUND_APPROVAL_REQUIRED')
            expected['revenue_delta_minor']=delta;expected['refund_payable_delta_minor']=refund
            if p['refund_id']:
                db.execute('INSERT INTO refund_context VALUES (?,?,?,?,0)',(source,p['refund_id'],oid,refund));self.putmeta(db,source,'refund',p['refund_id'],dict(calculation=c,approval_event=event['event_id']))
        elif kind=='refund_delivered':
            r=db.execute('SELECT * FROM refund_context WHERE source=? AND refund_id=?',(source,p['refund_id'])).fetchone();m=p['movement']
            if not r or r['delivered'] or r['order_id']!=oid or r['amount_minor']!=m['amount_minor'] or m['account']!='cash' or m['direction']!='out':raise DomainError('REFUND_DELIVERY_CONTEXT_INVALID')
            db.execute('UPDATE refund_context SET delivered=1 WHERE source=? AND refund_id=?',(source,p['refund_id']));db.execute('UPDATE sale_context SET reserved_minor=reserved_minor-?,delivered_minor=delivered_minor+? WHERE source=? AND order_id=?',(r['amount_minor'],r['amount_minor'],source,oid));expected['cash_delta_minor']=-r['amount_minor'];expected['refund_payable_delta_minor']=-r['amount_minor'];self.putmeta(db,source,'delivery',p['refund_id'],event['event_id'])
        elif kind=='refund_voided':
            r=db.execute('SELECT * FROM refund_context WHERE source=? AND refund_id=?',(source,p['refund_id'])).fetchone();meta=self.meta(db,source,'refund',p['refund_id'])
            if not r or not meta or r['delivered'] or r['order_id']!=oid or meta['approval_event']!=p['reversed_cancellation_event_id'] or p['released_minor']!=r['amount_minor'] or p['restored_due_minor']!=meta['calculation']['prior_due_minor']:raise DomainError('REFUND_VOID_CONTEXT_INVALID')
            expected['revenue_delta_minor']=p['restored_due_minor']-ctx['due_minor'];expected['refund_payable_delta_minor']=-r['amount_minor'];self.set_due(db,source,oid,p['restored_due_minor']);db.execute('UPDATE sale_context SET reserved_minor=0 WHERE source=? AND order_id=?',(source,oid));db.execute('UPDATE refund_context SET delivered=2 WHERE source=? AND refund_id=?',(source,p['refund_id']))
        elif kind in {'refund_uncertain','refund_resolved'}:
            r=db.execute('SELECT * FROM refund_context WHERE source=? AND refund_id=?',(source,p['refund_id'])).fetchone()
            if not r or r['order_id']!=oid:raise DomainError('REFUND_CONTEXT_INVALID')
            if kind=='refund_uncertain' and (r['delivered'] or r['amount_minor']!=p['reserved_minor']):raise DomainError('REFUND_CONTEXT_INVALID')
            if kind=='refund_resolved' and p['outcome']=='already_delivered' and (r['delivered']!=1 or self.meta(db,source,'delivery',p['refund_id'])!=p['related_delivery_event_id']):raise DomainError('REFUND_DELIVERY_CONTEXT_INVALID')
            if kind=='refund_resolved' and p['outcome']=='void' and r['delivered']!=2:raise DomainError('REFUND_VOID_CONTEXT_INVALID')
        elif kind=='expense_recorded':
            m=p['movement']
            if m['direction']!='out' or m['purpose']!='expense' or not m['amount_minor'] or (not p['attachment_hashes'] and not p['no_receipt_reason']):raise DomainError('EXPENSE_INVALID')
            if m['account'] in {'cash','bank'}:expected[m['account']+'_delta_minor']=-m['amount_minor']
            self.putmeta(db,source,'expense',p['expense_id'],dict(event_id=event['event_id'],effects=expected,active=True))
        elif kind=='expense_corrected':
            old=self.meta(db,source,'expense',p['expense_id'])
            if not old or not old['active'] or old['event_id']!=p['original_expense_event_id']:raise DomainError('EXPENSE_CORRECTION_CONTEXT_INVALID')
            for k in MONEY_EFFECTS:expected[k]=-old['effects'][k]
            old['active']=False;self.putmeta(db,source,'expense',p['expense_id'],old)
        elif kind=='cash_moved':
            if p['from_account']==p['to_account'] or not p['amount_minor']:raise DomainError('TRANSFER_INVALID')
            expected['cash_delta_minor']=p['amount_minor']*(int(p['to_account']=='drawer')-int(p['from_account']=='drawer'))
            expected['bank_delta_minor']=p['amount_minor']*(int(p['to_account']=='bank')-int(p['from_account']=='bank'))
        elif kind=='reserve_moved':expected['cash_delta_minor']=p['amount_minor']*(-1 if p['direction']=='in' else 1)
        elif kind=='cash_exchanged':
            for rows in [p['before_denominations'],p['after_denominations']]:count_total(dict(denominations=rows,total_minor=p['total_minor']))
        elif kind in {'closing_recorded','closing_corrected'}:
            c=p['closing'] if kind=='closing_corrected' else p;count_total(c['count'])
            if c['actual_minor']!=c['count']['total_minor'] or c['difference_minor']!=c['actual_minor']-c['expected_minor'] or c['retained_minor']+c['withdrawn_minor']!=c['actual_minor'] or c['reserve_minor']>c['withdrawn_minor']:raise DomainError('CLOSING_TOTAL_MISMATCH')
            if c['status']=='normal' and any(not x['resolved'] for x in c['exceptions']):raise DomainError('CLOSING_EXCEPTION_MISMATCH')
        elif kind in {'cash_counted'}:count_total(p)
        elif kind in {'shift_opened','shift_closed'}:count_total(p['count'])
        elif kind=='consumption_recorded':
            if self.meta(db,source,'consumption',p['consumption_id']):raise DomainError('CONSUMPTION_DUPLICATE_ID')
            if p['kind']=='adjustment':
                old=self.meta(db,source,'consumption',p['prior_consumption_id'])
                if not old or old['item_id']!=p['item_id'] or old.get('superseded'):raise DomainError('CONSUMPTION_ADJUSTMENT_CONTEXT_INVALID')
                old['superseded']=True;self.putmeta(db,source,'consumption',p['prior_consumption_id'],old)
            elif p['prior_consumption_id']:raise DomainError('CONSUMPTION_ADJUSTMENT_CONTEXT_INVALID')
            self.putmeta(db,source,'consumption',p['consumption_id'],dict(item_id=p['item_id'],facts=p['facts'],event_id=event['event_id'],superseded=False))
            if not p['facts']:expected['inventory']='pending'
            else:
                for f in p['facts']:quantity(f)
                expected['inventory']='measured' if all(f['kind']=='measured' for f in p['facts']) else 'theoretical' if all(f['kind']=='theoretical' for f in p['facts']) else 'pending'
            # Historic POS producers used pending for any non-measured record; it remains explicit unknown work.
            if event['effects']['inventory']=='pending' and expected['inventory']=='theoretical':expected['inventory']='pending'
            if event['effects']['inventory']!=expected['inventory']:raise DomainError('EVENT_INVENTORY_EFFECT_MISMATCH')
        elif kind in STATUS_EVENTS or kind=='cash_difference_recorded':pass
        else:raise DomainError('EVENT_ADAPTER_UNSUPPORTED')
        if any(expected[k]!=event['effects'][k] for k in MONEY_EFFECTS):raise DomainError('EVENT_EFFECT_MISMATCH')
        if kind!='consumption_recorded' and event['effects']['inventory']!='none':raise DomainError('EVENT_INVENTORY_EFFECT_MISMATCH')
        return expected
