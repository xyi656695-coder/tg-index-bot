"""V1.6 resource workflows. Existing PostgreSQL tables only; no migrations."""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager

PAGE_SIZE = 10
REPORT_REASONS = {"broken_link", "scam", "fake", "spam", "illegal", "other"}
RESOURCE_ACTIONS = {"approved", "rejected"}
REPORT_ACTIONS = {"in_review", "resolved", "dismissed"}


class WorkflowError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@contextmanager
def connection(readonly: bool):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                         sslmode=os.getenv("DB_SSLMODE", "require"), row_factory=dict_row) as conn:
        if readonly:
            conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        if not readonly:
            conn.execute("SET LOCAL lock_timeout = '2s'")
        yield conn


def iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else ""


def text(value, field, minimum, maximum):
    if not isinstance(value, str):
        raise WorkflowError(field + "格式不正确。")
    value = value.strip()
    if not minimum <= len(value) <= maximum or any(ord(c) < 32 and c not in "\n\t\r" for c in value):
        raise WorkflowError(f"{field}需要 {minimum}～{maximum} 个字符。")
    return value


def numeric_id(value) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > 2**63-1:
        raise WorkflowError("编号格式不正确。")
    return int(value)


def exact_fields(data, fields):
    if not isinstance(data, dict) or set(data) != set(fields):
        raise WorkflowError("请求参数不正确。")


def submission_payload(data, canonicalize):
    exact_fields(data, {"category", "name", "link", "description"})
    category = text(data["category"], "分类", 1, 60)
    name = text(data["name"], "名称", 2, 80)
    link = canonicalize(text(data["link"], "链接", 5, 500))
    if not link:
        raise WorkflowError("仅支持公开 Telegram 群组或频道链接。")
    description = text(data["description"], "介绍", 1, 500)
    return category, name, link, description


def audit(conn, user_id, action, target, target_id, detail):
    conn.execute("""INSERT INTO audit_logs(actor_user_id,action,target_type,target_id,details)
        VALUES (%s,%s,%s,%s,%s::jsonb)""",
        (user_id,action,target,str(target_id),json.dumps(detail,ensure_ascii=False)))


def event(conn, resource_id, directory_id, user_id, action, note):
    conn.execute("""INSERT INTO resource_review_events
        (resource_id,directory_id,actor_user_id,action,note) VALUES (%s,%s,%s,%s,%s)""",
        (resource_id,directory_id,user_id,action,note))


def resource_options():
    with connection(True) as conn:
        rows=conn.execute("""SELECT name FROM categories WHERE is_active IS TRUE
             ORDER BY sort_order ASC,id ASC""").fetchall()
    return [str(r["name"]) for r in rows if 1 <= len(str(r["name"])) <= 60]


def owner_view(user_id: int, page: int):
    with connection(True) as conn:
        rows=conn.execute("""SELECT r.id,r.name,r.link,r.description,r.status,r.created_at,r.reviewed_at,
                 COALESCE(c.name,'未分类') AS category
            FROM resources r LEFT JOIN categories c ON c.id=r.category_id
            WHERE r.created_by=%s ORDER BY r.created_at DESC,r.id DESC LIMIT %s OFFSET %s""",
            (user_id,PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return {"items":[{"id":str(r["id"]),"name":str(r["name"])[:150],"link":str(r["link"])[:500],
                      "description":str(r.get("description") or "")[:500],"status":r["status"],
                      "category":str(r["category"])[:60],"created_at":iso(r.get("created_at")),
                      "reviewed_at":iso(r.get("reviewed_at"))} for r in rows[:PAGE_SIZE]],
            "page":page,"has_more":len(rows)>PAGE_SIZE}


INVENTORY_STATES = ("pending","approved","rejected","disabled")

def inventory_view(page, status, query, canonicalize):
    """Read-only admin maintenance inventory; no submitter IDs or internal notes."""
    if type(page) is not int or not 1<=page<=1000 or status not in ("all",*INVENTORY_STATES) or not isinstance(query,str) or len(query)>80:
        raise ValueError("invalid inventory filter")
    query=query.strip()
    if query.startswith("@"):
        query=query[1:]
    with connection(True) as conn:
        rows=conn.execute("""SELECT r.id,r.name,r.link,r.status,r.created_at,
                   COALESCE(c.name,'未分类') AS category, COALESCE(c.is_active,FALSE) AS active
            FROM resources r LEFT JOIN categories c ON c.id=r.category_id
            WHERE (%s='all' OR r.status::text=%s)
              AND (%s='' OR strpos(lower(COALESCE(r.name,'')),lower(%s))>0
                    OR strpos(lower(COALESCE(r.link,'')),lower(%s))>0
                    OR strpos(lower(COALESCE(c.name,'')),lower(%s))>0)
            ORDER BY r.created_at DESC NULLS LAST,r.id DESC LIMIT %s OFFSET %s""",
            (status,status,query,query,query,query,PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return {"items":[{"id":str(row["id"]),"name":str(row["name"] or "")[:150],
                     "link":canonicalize(row["link"]),"status":row["status"] if row["status"] in INVENTORY_STATES else "other",
                     "category":str(row["category"])[:60],"category_active":bool(row["active"]),
                     "created_at":iso(row.get("created_at"))} for row in rows[:PAGE_SIZE]],
            "page":page,"has_more":len(rows)>PAGE_SIZE,"status":status}


def duplicates(conn, link, canonicalize, except_id=None):
    rows=conn.execute("SELECT id,link FROM resources").fetchall()
    return any(r["id"] != except_id and canonicalize(r["link"]) == link for r in rows)


def submit(data, user_id: int, canonicalize, legacy_links: set[str]):
    category,name,link,description=submission_payload(data,canonicalize)
    if link in legacy_links:
        raise WorkflowError("该入口已存在于原机器人目录，请勿重复提交。",409)
    with connection(False) as conn:
        # Serialize Mini App mutations and conflict with concurrent resource writes.
        # The old Bot's separate read-before-insert is not changed by this lock.
        conn.execute("LOCK TABLE resources IN SHARE ROW EXCLUSIVE MODE")
        current=conn.execute("SELECT id FROM categories WHERE name=%s AND is_active IS TRUE FOR SHARE",(category,)).fetchone()
        if not current:
            raise WorkflowError("该分类未启用，请刷新分类列表。",409)
        if duplicates(conn,link,canonicalize):
            raise WorkflowError("该链接已有收录或审核记录，请勿重复提交；需要重新审核请联系管理员。",409)
        row=conn.execute("""INSERT INTO resources(category_id,name,link,description,status,created_by)
            VALUES (%s,%s,%s,%s,'pending',%s) RETURNING id,status,created_at""",
            (current["id"],name,link,description,user_id)).fetchone()
        audit(conn,user_id,"submit_resource","resource",row["id"],{"category":category,"name":name,"link":link,"origin":"miniapp"})
        event(conn,row["id"],None,user_id,"submitted","用户通过 Mini App 提交待审核")
    return {"id":str(row["id"]),"status":"pending","created_at":iso(row["created_at"])}


def check_review_payload(data):
    exact_fields(data,{"id","decision","note"})
    resource_id=numeric_id(data["id"])
    status=data["decision"]
    if not isinstance(status,str) or status not in RESOURCE_ACTIONS:
        raise WorkflowError("审核状态无效。")
    note=text(data["note"],"审核说明",1 if status=="rejected" else 0,500)
    return resource_id,status,note or "管理员审核通过"


def review(data, admin_id: int, canonicalize, legacy_links: set[str], allow_approval: bool, verify_chat):
    resource_id,status,note=check_review_payload(data)
    expected_link=None
    if status=="approved":
        if not allow_approval:
            raise WorkflowError("直接通过尚未启用，请使用原机器人审核，避免目录不同步。",403)
        with connection(True) as conn:
            snapshot=conn.execute("SELECT link FROM resources WHERE id=%s AND status='pending'",(resource_id,)).fetchone()
        if not snapshot:
            raise WorkflowError("申请已处理或不存在，请刷新。",409)
        expected_link=canonicalize(snapshot["link"])
        if not expected_link or expected_link in legacy_links:
            raise WorkflowError("链接不是可直接审批的公开 Telegram 入口，或已存在于原机器人目录。",409)
        raw,kind,aliases=verify_chat(expected_link.rsplit("/",1)[1])
        if not raw or kind not in {"channel","supergroup"}:
            raise WorkflowError("未能核实公开群组或频道，请在机器人内人工核查。",409)
        if any(alias in legacy_links for alias in aliases):
            raise WorkflowError("资源的其他公开入口已存在于原机器人目录。",409)
    with connection(False) as conn:
        conn.execute("LOCK TABLE resources IN SHARE ROW EXCLUSIVE MODE")
        row=conn.execute("""SELECT id,link,category_id,status,created_by,directory_id FROM resources
            WHERE id=%s AND status='pending' FOR UPDATE""",(resource_id,)).fetchone()
        if not row:
            raise WorkflowError("申请已处理或不存在，请刷新。",409)
        if status=="approved":
            link=canonicalize(row["link"])
            if link != expected_link:
                raise WorkflowError("资源链接已变化，请刷新后重新核查。",409)
            cat=conn.execute("SELECT id FROM categories WHERE id=%s AND is_active IS TRUE FOR SHARE",(row["category_id"],)).fetchone()
            if not cat:
                raise WorkflowError("分类未启用，请在机器人中核查。",409)
            if any(duplicates(conn,alias,canonicalize,resource_id) for alias in {link}|aliases):
                raise WorkflowError("已有同一公开资源的收录或审核记录，请在机器人内人工核查。",409)
        changed=conn.execute("""UPDATE resources SET status=%s,review_note=%s,reviewed_by=%s,
                reviewed_at=NOW(),updated_at=NOW() WHERE id=%s AND status='pending' RETURNING id""",
                (status,note,admin_id,resource_id)).fetchone()
        if not changed:
            raise WorkflowError("申请已被其他操作处理，请刷新。",409)
        audit(conn,admin_id,"approve_resource" if status=="approved" else "reject_resource",
              "resource",resource_id,{"status":status,"reason":note,"origin":"miniapp"})
        event(conn,resource_id,row.get("directory_id"),admin_id,status,note)
    return {"id":str(resource_id),"status":status,"_notify_user":row.get("created_by"),"_note":note}


def report_payload(data):
    exact_fields(data,{"id","reason","details"})
    username=text(data["id"],"资源标识",4,32).lower()
    if not re.fullmatch(r"[a-z][a-z0-9_]{3,31}",username):
        raise WorkflowError("资源标识不正确。")
    reason=data["reason"]
    if not isinstance(reason,str) or reason not in REPORT_REASONS:
        raise WorkflowError("请选择有效举报原因。")
    details=text(data["details"],"问题说明",1,1000)
    return username,reason,details


def create_report(data, user_id: int, canonicalize):
    username,reason,details=report_payload(data)
    link="https://t.me/"+username
    with connection(False) as conn:
        conn.execute("LOCK TABLE resource_reports IN SHARE ROW EXCLUSIVE MODE")
        rows=conn.execute("""SELECT r.id,r.link,r.status,r.directory_id,
              COALESCE(c.is_active,FALSE) AS active FROM resources r
              LEFT JOIN categories c ON c.id=r.category_id FOR SHARE OF r""").fetchall()
        matches=[r for r in rows if canonicalize(r["link"])==link]
        if len(matches)!=1 or matches[0]["status"]!="approved" or not matches[0]["active"]:
            raise WorkflowError("资源未收录、存在重复或已下架，请使用反馈群。",409)
        directory_id=str(matches[0].get("directory_id") or "")
        if not re.fullmatch(r"[1-9][0-9]{0,18}",directory_id):
            raise WorkflowError("该资源尚未获得原 Bot 的目录编号，请使用反馈群。",409)
        existing=conn.execute("""SELECT id,status FROM resource_reports WHERE directory_id=%s
                 AND reporter_user_id=%s AND status IN ('pending','in_review') LIMIT 1""",
                (directory_id,user_id)).fetchone()
        if existing:
            return {"id":str(existing["id"]),"status":existing["status"],"duplicate":True}
        row=conn.execute("""INSERT INTO resource_reports(directory_id,reporter_user_id,reason_code,details)
                VALUES (%s,%s,%s,%s) RETURNING id,status""",
                (directory_id,user_id,reason,details)).fetchone()
        audit(conn,user_id,"submit_resource_report","resource_report",row["id"],
              {"directory_id":directory_id,"reason_code":reason,"origin":"miniapp"})
    return {"id":str(row["id"]),"status":row["status"],"duplicate":False}


def reports_view(page):
    with connection(True) as conn:
        rows=conn.execute("""SELECT rr.id,rr.directory_id,rr.reason_code,rr.details,rr.status,rr.created_at,
                         r.name,r.link
             FROM resource_reports rr LEFT JOIN LATERAL (
                 SELECT name,link FROM resources WHERE directory_id::text=rr.directory_id
                 ORDER BY CASE WHEN status='approved' THEN 0 ELSE 1 END,id DESC LIMIT 1
             ) r ON TRUE WHERE rr.status IN ('pending','in_review')
             ORDER BY rr.created_at ASC,rr.id ASC LIMIT %s OFFSET %s""",
             (PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return {"items":[{"id":str(r["id"]),"directory_id":str(r["directory_id"]),
                "name":str(r.get("name") or "")[:150],"link":str(r.get("link") or "")[:500],
                "reason":r["reason_code"],"details":str(r.get("details") or "")[:1000],
                "status":r["status"],"created_at":iso(r["created_at"])} for r in rows[:PAGE_SIZE]],
            "page":page,"has_more":len(rows)>PAGE_SIZE}


def resolve_report(data, admin_id):
    exact_fields(data,{"id","decision","note"})
    report_id=numeric_id(data["id"])
    status=data["decision"]
    if not isinstance(status,str) or status not in REPORT_ACTIONS:
        raise WorkflowError("举报处理状态不正确。")
    note=text(data["note"],"处理说明",1,500)
    with connection(False) as conn:
        row=conn.execute("""UPDATE resource_reports SET status=%s,reviewed_by=%s,review_note=%s,
             updated_at=NOW(),resolved_at=CASE WHEN %s IN ('resolved','dismissed') THEN NOW() ELSE NULL END
             WHERE id=%s AND status IN ('pending','in_review') AND status<>%s
             RETURNING id,reporter_user_id""",(status,admin_id,note,status,report_id,status)).fetchone()
        if not row:
            raise WorkflowError("举报已处理或状态未变化，请刷新。",409)
        audit(conn,admin_id,"review_resource_report","resource_report",report_id,
              {"status":status,"note":note,"origin":"miniapp"})
    return {"id":str(report_id),"status":status,"_notify_user":row.get("reporter_user_id"),"_note":note}


def audit_view(page):
    with connection(True) as conn:
        rows=conn.execute("""SELECT id,action,target_type,target_id,created_at FROM audit_logs
              WHERE target_type IN ('resource','resource_report')
              ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s""",
              (PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return {"items":[{"id":str(r["id"]),"action":str(r["action"])[:80],"target_type":r["target_type"],
                    "target_id":str(r["target_id"])[:30],"created_at":iso(r["created_at"])} for r in rows[:PAGE_SIZE]],
            "page":page,"has_more":len(rows)>PAGE_SIZE}


def schema_preflight():
    """Read-only capability check, without any test INSERT/UPDATE."""
    required={
        "categories":{"id","name","is_active","sort_order"},
        "resources":{"id","category_id","name","link","description","status","created_by","created_at","updated_at","review_note","reviewed_by","reviewed_at","directory_id"},
        "resource_review_events":{"id","resource_id","directory_id","actor_user_id","action","note"},
        "resource_reports":{"id","directory_id","reporter_user_id","reason_code","details","status","reviewed_by","review_note","created_at","updated_at","resolved_at"},
        "audit_logs":{"id","actor_user_id","action","target_type","target_id","details","created_at"},
    }
    privileges={"categories":"SELECT,UPDATE","resources":"SELECT,INSERT,UPDATE",
                "resource_review_events":"INSERT","resource_reports":"SELECT,INSERT,UPDATE",
                "audit_logs":"SELECT,INSERT"}
    with connection(True) as conn:
        rows=conn.execute("""SELECT table_name,column_name FROM information_schema.columns
              WHERE table_schema=current_schema() AND table_name=ANY(%s)""",(list(required),)).fetchall()
        present={name:set() for name in required}
        for r in rows:
            present[r["table_name"]].add(r["column_name"])
        missing=[f"{table}.{col}" for table,cols in required.items() for col in sorted(cols-present[table])]
        denied=[]
        if not missing:
            for table,access in privileges.items():
                # has_table_privilege accepts a list as ANY, so check each separately.
                for privilege in access.split(","):
                    if not conn.execute("SELECT has_table_privilege(%s,%s) AS allowed",(table,privilege)).fetchone()["allowed"]:
                        denied.append(table+":"+privilege)
            for table in ("resources","resource_review_events","resource_reports","audit_logs"):
                row=conn.execute("SELECT pg_get_serial_sequence(%s,'id') AS seq",(table,)).fetchone()
                if row["seq"] and not conn.execute("SELECT has_sequence_privilege(%s,'USAGE') AS allowed",(row["seq"],)).fetchone()["allowed"]:
                    denied.append(table+":sequence")
    return {"schema_ok":not missing,"write_privileges_ok":not missing and not denied,"missing":missing,"denied":denied}
