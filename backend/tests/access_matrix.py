"""Builds a well-formed request for any route from the app's own OpenAPI schema.

The access matrix test calls every route with a request that passes validation, so a 422 can never
hide a missing authorization check: the route has to reach the handler (or its guard) to answer.
"""
import re
from fastapi.routing import APIRoute

UNKNOWN_ID = "000000000000000000000001"
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
SKIP_PATH = re.compile(r"^/(docs|redoc|openapi\.json)")


def all_operations(app):
    """Every (METHOD, path) the API serves, from the route table."""
    ops = set()
    for route in app.routes:
        if isinstance(route, APIRoute) and not SKIP_PATH.match(route.path):
            for method in route.methods:
                if method in METHODS:
                    ops.add((method, route.path))
    return sorted(ops)


def _resolve(schema, spec):
    seen = 0
    while isinstance(schema, dict) and "$ref" in schema and seen < 20:
        node = spec
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema, seen = node, seen + 1
    return schema or {}


def sample(schema, spec, ids, name="", depth=0):
    """A value that satisfies `schema`. Fields named like an id take the ids given (or an unknown id)."""
    schema = _resolve(schema, spec)
    if name in ids:
        return ids[name]
    for key in ("anyOf", "oneOf"):
        if schema.get(key):
            options = [o for o in schema[key] if _resolve(o, spec).get("type") != "null"]
            return sample(options[0] if options else schema[key][0], spec, ids, name, depth)
    if schema.get("allOf"):
        merged = {}
        for part in schema["allOf"]:
            part = _resolve(part, spec)
            merged.setdefault("properties", {}).update(part.get("properties", {}))
            merged.setdefault("required", []).extend(part.get("required", []))
            if "type" in part:
                merged["type"] = part["type"]
        return sample(merged, spec, ids, name, depth)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        if depth > 4:
            return {}
        required = schema.get("required", [])
        props = schema.get("properties", {})
        return {k: sample(props.get(k, {}), spec, ids, k, depth + 1) for k in required}
    if kind == "array":
        item = schema.get("items", {})
        return [sample(item, spec, ids, name, depth + 1)] * int(schema.get("minItems", 0) or 0)
    if kind == "integer":
        return int(schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1 if "exclusiveMinimum" in schema else 1))
    if kind == "number":
        return float(schema.get("minimum", 1))
    if kind == "boolean":
        return False
    if kind == "string" or kind is None:
        fmt = schema.get("format")
        if fmt == "date":
            return "2026-01-02"
        if fmt == "date-time":
            return "2026-01-02T03:04:05Z"
        if fmt == "email":
            return "someone@example.com"
        alternatives = re.fullmatch(r"\^\(([\w|]+)\)\$", schema.get("pattern", ""))
        if alternatives:  # e.g. "^(add|remove)$": any listed value satisfies it
            return alternatives.group(1).split("|")[0]
        if name.endswith("_id") or name == "id":
            return UNKNOWN_ID
        return "x" * max(1, int(schema.get("minLength", 1) or 1))
    return None


def build(method, path, spec, ids):
    """(url path, kwargs for requests) for one route."""
    op = spec["paths"].get(path, {}).get(method.lower(), {})
    url = path
    query, files, data, body = {}, None, None, None
    for param in op.get("parameters", []):
        param = _resolve(param, spec)
        value = sample(param.get("schema", {}), spec, ids, param["name"])
        if param["in"] == "path":
            url = url.replace("{%s}" % param["name"], str(value))
        elif param["in"] == "query" and (param.get("required") or param["name"] in ids):
            # Optional league/team/draft filters are sent too: they are how a route scopes itself.
            query[param["name"]] = value
    url = re.sub(r"\{[^}]+\}", UNKNOWN_ID, url)  # path params that carry no schema
    content = (op.get("requestBody") or {}).get("content", {})
    if "application/json" in content:
        body = sample(content["application/json"].get("schema", {}), spec, ids)
    elif "multipart/form-data" in content:
        schema = _resolve(content["multipart/form-data"].get("schema", {}), spec)
        files, data = {}, {}
        for key, prop in schema.get("properties", {}).items():
            prop = _resolve(prop, spec)
            if prop.get("format") == "binary" or prop.get("items", {}).get("format") == "binary":
                files[key] = ("probe.txt", b"x", "text/plain")
            elif key in schema.get("required", []):
                data[key] = sample(prop, spec, ids, key)
    elif method != "GET":
        body = {}
    kwargs = {"params": query}
    if files is not None:
        kwargs.update(files=files, data=data)
    elif body is not None:
        kwargs["json"] = body
    return url, kwargs
