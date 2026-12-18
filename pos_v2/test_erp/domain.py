"""Shared domain values: no connection to the existing ERP."""
from datetime import datetime,timezone
from decimal import Decimal
import re
from zoneinfo import ZoneInfo
from ..contracts import DomainError
from .pricing import money


def effects(revenue=0,cash=0,bank=0,payable=0,inventory='none'):
    return dict(revenue_delta_minor=revenue,cash_delta_minor=cash,bank_delta_minor=bank,refund_payable_delta_minor=payable,inventory=inventory)


def result(kind,ident,snapshot=None,state=None,warnings=None):
    return dict(resource_type=kind,resource_id=ident,snapshot=snapshot,task_state=state,download_url=None,warnings=warnings or [],replayed=False)


def today():return datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()


def reason(value):
    if not isinstance(value,str) or not value.strip():raise DomainError('REASON_REQUIRED')
    return value.strip()


def count_total(count):
    rows=count['denominations']
    if len({r['denomination_minor'] for r in rows})!=len(rows):raise DomainError('DENOMINATION_DUPLICATE')
    total=sum(r['denomination_minor']*r['count'] for r in rows)
    if total!=count['total_minor']:raise DomainError('COUNT_MISMATCH')
    return money(total)


def quantity(f):
    if set(f)!={'ingredient_id','unit','kind','actual','minimum','maximum','basis'} or f['kind'] not in {'measured','theoretical','range','unknown'} or not isinstance(f['basis'],str) or len(f['basis'])>200 or not isinstance(f['unit'],str) or not 1<=len(f['unit'])<=16:raise DomainError('QUANTITY_FACT_INVALID')
    for value in [f['actual'],f['minimum'],f['maximum']]:
        if value is not None and (not isinstance(value,str) or len(value)>24 or not re.fullmatch(r'(0|[1-9][0-9]*)(\.[0-9]{1,6})?',value)):raise DomainError('QUANTITY_FACT_INVALID')
    k,a,lo,hi=f['kind'],f['actual'],f['minimum'],f['maximum']
    valid=(a is not None and lo is None and hi is None) if k in {'measured','theoretical'} else ((a is None and lo is not None and hi is not None and Decimal(lo)<=Decimal(hi)) if k=='range' else a is lo is hi is None)
    if not valid or not f['basis'].strip():raise DomainError('QUANTITY_FACT_INVALID')


def timestamp(value):
    try:
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        if parsed.tzinfo is None:raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    except (ValueError,TypeError,AttributeError):raise DomainError('TIME_INVALID')
