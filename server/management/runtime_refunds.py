"""Receipt-specific refund requests. Posting records a real-world payment, never initiates one."""
from datetime import datetime

from psycopg.types.json import Jsonb
from business.store import Problem, uid
from .runtime_workbench import CHINA_TZ, RENEWAL_DETAIL_SOURCE, RENEWAL_REPORT_TIME, RENEWAL_DETAIL_GIFTS


class ReceiptRefunds:
    @staticmethod
    def _refund_original(db,org,kind,key):
        if kind=='renewal':
            return db.execute(f"""SELECT r.student_id,r.actor_id,r.campus_id,r.source_ref,r.amount_cents,
                {RENEWAL_REPORT_TIME} AS occurred_at,r.units_added,{RENEWAL_DETAIL_GIFTS} AS gifted_units,
                ARRAY[r.followup_teacher_id] AS beneficiaries,coalesce(adj.cents,rr.renewal_cents,r.renewal_bonus_cents) AS bonus,
                coalesce(rr.renewal_cents,r.renewal_bonus_cents) AS original_bonus,
                co.name AS course
                FROM {RENEWAL_DETAIL_SOURCE}
                JOIN courses co ON co.org_id=r.org_id AND co.id=r.course_id
                LEFT JOIN approved_reward_amounts adj ON adj.org_id=r.org_id AND adj.kind='renewal' AND adj.receipt_id=r.id
                LEFT JOIN pending_renewal_rules p ON p.renewal_id=r.id
                LEFT JOIN campus_reward_rules rr ON rr.id=p.rule_id
                WHERE r.org_id=%s AND r.id=%s""",(org,key)).fetchone()
        if kind=='enrollment':
            return db.execute("""SELECT e.student_id,e.actor_id,c.campus_id,e.source_ref,ep.amount_cents,
                e.occurred_at,ob.units AS units_added,e.gifted_units,
                ARRAY[e.recommended_teacher_id,e.trial_teacher_id,b.recipient_id] AS beneficiaries,
                coalesce(adj.cents,b.cents) AS bonus,b.cents AS original_bonus,co.name AS course
                FROM enrollment_records e JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                JOIN enrollment_payments ep ON ep.org_id=e.org_id AND ep.enrollment_id=e.id
                JOIN opening_balances ob ON ob.org_id=e.org_id AND ob.student_id=e.student_id AND ob.review_ref=e.source_ref
                LEFT JOIN approved_reward_amounts adj ON adj.org_id=e.org_id AND adj.kind='enrollment' AND adj.receipt_id=e.id
                LEFT JOIN enrollment_bonus_claims b ON b.org_id=e.org_id AND b.enrollment_id=e.id
                WHERE e.org_id=%s AND e.id=%s""",(org,key)).fetchone()

    def _refund_fact(self,db,actor,kind,key):
        org=actor['org_id']
        row=self._refund_original(db,org,kind,key)
        if not row or not row['campus_id'] or ('performance_reviewer' not in actor['roles']
                and row['campus_id']!=actor.get('campus_id')):
            raise Problem(404,'refund_missing','未找到本校区原单，请核对实收与学员档案')
        if 'performance_reviewer' not in actor['roles']:
            self._scope_student_write(db,actor,row['student_id'])
        if row['gifted_units'] is None or row['units_added']<row['gifted_units']:
            raise Problem(409,'refund_split','原单购买及赠送课时不明确，请先人工核对')
        balance=db.execute("""SELECT b.units,b.revision,s.name FROM student_balances b
            JOIN students s ON s.id=b.student_id AND s.org_id=b.org_id
            WHERE b.org_id=%s AND b.student_id=%s FOR UPDATE OF b""",(org,row['student_id'])).fetchone()
        if not balance:
            raise Problem(409,'refund_balance','余额尚未核实')
        ledger=db.execute("""SELECT min(l.units) AS floor FROM balance_ledger l
            JOIN balance_ledger receipt ON receipt.org_id=l.org_id AND receipt.student_id=l.student_id
             AND receipt.revision<=l.revision AND receipt.source_event_id=%s AND receipt.kind=%s
            WHERE l.org_id=%s AND l.student_id=%s""",
            (key,'opening' if kind=='enrollment' else 'renewal',org,row['student_id'])).fetchone()
        if ledger['floor'] is None:
            raise Problem(409,'refund_ledger','缺少可核对的原始流水，请人工核对')
        returned=db.execute("""SELECT coalesce(sum(amount_cents),0) AS money,
            coalesce(sum(purchased_units),0) AS paid, coalesce(sum(gifted_units),0) AS gifts
            FROM receipt_refunds WHERE org_id=%s AND kind=%s AND receipt_id=%s AND status='posted'""",
            (org,kind,key)).fetchone()
        month=datetime.fromtimestamp(row['occurred_at'],CHINA_TZ).strftime('%Y-%m')
        published=bool(db.execute("SELECT 1 FROM payroll_runs WHERE org_id=%s AND month=%s",(org,month)).fetchone())
        return dict(row,**balance,month=month,published=published,recoverable=max(0,min(ledger['floor'],balance['units'])),money_left=row['amount_cents']-returned['money'],
                    paid_left=row['units_added']-row['gifted_units']-returned['paid'],gift_left=row['gifted_units']-returned['gifts'])

    @staticmethod
    def _validate_refund(fact,data):
        paid,gifts,amount=data['purchased_units'],data['gifted_units'],data['amount_cents']
        if fact['revision']!=data['balance_revision']:
            raise Problem(409,'refund_stale','课时余额有变化，请退回后重新核对')
        if not 0<amount<=fact['money_left'] or not 0<=paid<=fact['paid_left'] or not 0<=gifts<=fact['gift_left']:
            raise Problem(422,'refund_excess','退款金额或回收课时超出原单剩余可退范围')
        if amount==fact['money_left'] and paid+gifts!=fact['paid_left']+fact['gift_left']:
            raise Problem(422,'refund_full','全额退款应核对并收回原单全部剩余课时')
        if paid+gifts>fact['recoverable']:
            raise Problem(409,'refund_consumed','当前余额不足以收回这些课时，请人工核对已使用课时')

    def request_refund(self,token,kind,key,data=None):
        def run(db,actor):
            self._require_campus_administrator(actor)
            org=actor['org_id']
            self._lock_lesson_schedule(db,org)
            fact=self._refund_fact(db,actor,kind,key)
            if not data:
                return {k:v for k,v in fact.items() if k not in ('actor_id','beneficiaries')}
            self._validate_refund(fact,data)
            if not data['reason'].strip() or data['source_ref']!=fact['source_ref']:
                raise Problem(422,'refund_reason','请核对原单编号并填写退款原因')
            rid,now=uid(),self.clock()
            if not db.execute("""INSERT INTO receipt_refunds
                (id,org_id,campus_id,student_id,kind,receipt_id,source_ref,original_month,status,
                 amount_cents,purchased_units,gifted_units,balance_revision,requested_by,requested_at,reason,original)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (rid,org,fact['campus_id'],fact['student_id'],kind,key,fact['source_ref'],fact['month'],
                 data['amount_cents'],data['purchased_units'],data['gifted_units'],fact['revision'],actor['id'],
                 now,data['reason'].strip(),Jsonb(fact))).rowcount:
                raise Problem(409,'refund_pending','本单已有退款申请，请先处理原申请')
            self._audit(db,actor,'refund_requested',rid,{'receipt_id':key,'kind':kind},now)
            return {'id':rid,'status':'pending'}
        return self.command(token,'user',run)

    def process_refund(self,token,rid,action,note):
        def run(db,actor):
            org,user=actor['org_id'],actor['id']
            posting=action=='posted'
            if posting:
                self._require_campus_administrator(actor)
            else:
                self._require_payroll_reviewer(actor)
            self._lock_lesson_schedule(db,org)
            row=db.execute("SELECT * FROM receipt_refunds WHERE org_id=%s AND id=%s FOR UPDATE",(org,rid)).fetchone()
            if not row or posting and row['campus_id']!=actor['campus_id']:
                raise Problem(404,'refund_missing','未找到退款申请')
            text=note.strip()
            if not text:
                raise Problem(422,'refund_note','请填写处理说明或退款凭证编号')
            if not posting and user in [row['requested_by'],row['original']['actor_id'],*row['original']['beneficiaries']]:
                raise Problem(403,'refund_independent','经办人、申请人及受益人不能复核本单')
            if row['status']=='posted' and posting and row['proof']==text and user==row['posted_by']:
                return {'status':'posted','duplicate':True}
            allowed={'pending':('approved','rejected'),'approved':('posted','rejected')}
            if action not in allowed.get(row['status'],()):
                raise Problem(409,'refund_changed','申请已处理或未审核通过，请刷新')
            now=self.clock()
            if action!='rejected':
                fact=self._refund_fact(db,actor,row['kind'],row['receipt_id'])
                self._validate_refund(fact,row)
                if fact!=row['original']:
                    raise Problem(409,'refund_changed','原单、余额或工资状态已变化，请退回重提')
            if posting:
                if db.execute("SELECT 1 FROM receipt_refunds WHERE org_id=%s AND proof=%s",(org,text)).fetchone():
                    raise Problem(409,'refund_proof','该退款凭证已登记')
                units=row['purchased_units']+row['gifted_units']
                self._debit(db,actor,dict(student_id=row['student_id'],charge_units=units,
                    balance_units=fact['units'],balance_revision=fact['revision']),'reversal','refund-'+rid,
                    fact['revision'],now,'退款冲账 '+row['source_ref'])
                db.execute("""UPDATE receipt_refunds SET status='posted',posted_by=%s,posted_at=%s,proof=%s
                    WHERE id=%s""",(user,now,text,rid))
            else:
                db.execute("""UPDATE receipt_refunds SET status=%s,reviewed_by=%s,reviewed_at=%s,review_note=%s
                    WHERE id=%s""",(action,user,now,text,rid))
            self._audit(db,actor,'refund_'+action,rid,{'note':text,'amount_cents':row['amount_cents']},now)
            return {'status':action,'duplicate':False}
        return self.command(token,'user',run)

    @staticmethod
    def _refund_rows(db,org,campus,start,end):
        return db.execute("""SELECT r.id,r.kind,r.source_ref,r.original_month,r.status,r.reason,r.amount_cents,
            r.purchased_units,r.gifted_units,r.requested_at,r.review_note,r.proof,r.posted_at,r.campus_id,
            r.original->>'course' AS course,r.original->>'name' AS student_name,c.name AS campus_name,
            r.original->>'units' AS balance_before,r.original->>'bonus' AS original_bonus,u.display_name AS requester,
            r.original->>'amount_cents' AS original_cents,r.original->>'published' AS published
            FROM receipt_refunds r JOIN campuses c ON c.org_id=r.org_id AND c.id=r.campus_id
            JOIN users u ON u.org_id=r.org_id AND u.id=r.requested_by
            WHERE r.org_id=%s AND (%s::text IS NULL OR r.campus_id=%s)
            AND (r.status IN ('pending','approved') OR coalesce(r.posted_at,r.reviewed_at) BETWEEN %s AND %s)
            ORDER BY r.requested_at DESC,r.id""",(org,campus,campus,start,end-1)).fetchall()
