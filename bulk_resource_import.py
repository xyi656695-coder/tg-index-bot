"""Validation helpers for atomic bulk import of public directory resources."""
from urllib.parse import urlsplit


class BulkResourceImportError(ValueError):
    """Raised when any row in a bulk import batch is invalid."""


def parse_bulk_resource_rows(lines, existing_links=(), limit=20):
    rows = []
    errors = []
    seen_links = {str(link).strip().lower() for link in existing_links if str(link).strip()}
    batch_links = set()

    for line_number, raw_line in enumerate(lines, start=1):
        line = str(raw_line).strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split("|", 3)]
        if len(parts) != 4:
            errors.append(f"第 {line_number} 行：必须包含分类、名称、链接、简介四个字段。")
            continue
        category, name, link, description = parts
        if not category or not name or not link:
            errors.append(f"第 {line_number} 行：分类、名称和链接不能为空。")
            continue
        if len(name) > 80:
            errors.append(f"第 {line_number} 行：名称不能超过 80 个字符。")
            continue
        if len(description) > 500:
            errors.append(f"第 {line_number} 行：简介不能超过 500 个字符。")
            continue
        try:
            parsed = urlsplit(link)
            valid_link = parsed.scheme in ("http", "https") and bool(parsed.netloc)
        except ValueError:
            valid_link = False
        if not valid_link:
            errors.append(f"第 {line_number} 行：链接必须是有效的 http:// 或 https:// 地址。")
            continue
        normalized_link = link.lower()
        if normalized_link in seen_links or normalized_link in batch_links:
            errors.append(f"第 {line_number} 行：链接重复，已存在于目录或本批次中。")
            continue
        batch_links.add(normalized_link)
        rows.append({
            "category": category,
            "name": name,
            "link": link,
            "description": description,
        })

    if len(rows) > limit:
        errors.append(f"本批次最多允许 {limit} 条，当前有效行数为 {len(rows)} 条。")
    if not rows and not errors:
        errors.append("没有读取到资源行。")
    if errors:
        raise BulkResourceImportError("\n".join(errors))
    return rows
