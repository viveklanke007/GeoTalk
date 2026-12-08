"""
MongoDB Adapter and Session Layer for GeoTalk.
Provides SQLAlchemy-compatible MongoSession and MongoQuery interfaces backed by local MongoDB Community Edition.
"""

from datetime import datetime, timezone
import decimal
import enum
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import pymongo
from pymongo.collection import Collection
from pymongo.database import Database

from sqlalchemy.sql.elements import (
    BinaryExpression,
    BooleanClauseList,
    UnaryExpression,
    True_,
    False_,
    Null,
    ColumnElement,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import InstrumentedAttribute
import pymongo.errors
from sqlalchemy.sql.functions import Function

from app.config import get_settings

_settings = get_settings()

# Global MongoDB Client & Database
_mongo_client: Optional[pymongo.MongoClient] = None
_mongo_db: Optional[Database] = None


def get_mongo_client() -> pymongo.MongoClient:
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = pymongo.MongoClient(
            _settings.MONGODB_URL,
            serverSelectionTimeoutMS=5000,
            maxPoolSize=50,
            connect=True
        )
    return _mongo_client


def get_mongo_db() -> Database:
    global _mongo_db
    if _mongo_db is None:
        client = get_mongo_client()
        _mongo_db = client[_settings.MONGODB_DB_NAME]
    return _mongo_db


def get_next_id(collection_name: str) -> int:
    """Generates an atomic auto-increment integer ID for a MongoDB collection."""
    db = get_mongo_db()
    ret = db["counters"].find_one_and_update(
        {"_id": collection_name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=pymongo.ReturnDocument.AFTER
    )
    return int(ret["seq"])


class RowTuple(tuple):
    """Tuple supporting attribute-style and index-style column access."""
    def __new__(cls, values, keys=None):
        obj = super().__new__(cls, values)
        obj._keys = list(keys) if keys else []
        return obj

    def __getattr__(self, name: str):
        if name in self._keys:
            idx = self._keys.index(name)
            return self[idx]
        raise AttributeError(f"RowTuple has no attribute '{name}'")


def _extract_val(val_node: Any) -> Any:
    if hasattr(val_node, "value"):
        val = val_node.value
    elif isinstance(val_node, True_):
        val = True
    elif isinstance(val_node, False_):
        val = False
    elif isinstance(val_node, Null):
        val = None
    elif hasattr(val_node, "key"):
        val = val_node.key
    else:
        val = val_node

    if isinstance(val, enum.Enum):
        return val.value
    if isinstance(val, decimal.Decimal):
        return float(val)
    if isinstance(val, datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=timezone.utc)
        return val.astimezone(timezone.utc)
    return val


def _get_column_name(node: Any) -> str:
    if hasattr(node, "key") and node.key:
        return node.key
    if hasattr(node, "name") and node.name:
        return node.name
    if isinstance(node, InstrumentedAttribute):
        return node.key
    return str(node)


def compile_criterion(expr: Any) -> Dict[str, Any]:
    """Compiles a SQLAlchemy filter criterion into a MongoDB query dictionary."""
    if isinstance(expr, BinaryExpression):
        col = _get_column_name(expr.left)
        val = _extract_val(expr.right)
        op_name = getattr(expr.operator, "__name__", str(expr.operator))

        if op_name == "eq":
            return {col: val}
        elif op_name == "ne":
            return {col: {"$ne": val}}
        elif op_name == "gt":
            return {col: {"$gt": val}}
        elif op_name == "lt":
            return {col: {"$lt": val}}
        elif op_name == "ge":
            return {col: {"$gte": val}}
        elif op_name == "le":
            return {col: {"$lte": val}}
        elif op_name in ("in_op", "in_"):
            return {col: {"$in": list(val) if hasattr(val, "__iter__") and not isinstance(val, str) else [val]}}
        elif op_name in ("not_in_op", "notin_op", "not_in", "notin_"):
            return {col: {"$nin": list(val) if hasattr(val, "__iter__") and not isinstance(val, str) else [val]}}
        elif op_name == "is_":
            return {col: val}
        elif op_name == "is_not":
            return {col: {"$ne": val}}
        elif op_name in ("like_op", "ilike_op"):
            if isinstance(val, str):
                pat = re.escape(val).replace(r"\%", ".*").replace(r"\_", ".")
                return {col: {"$regex": f"^{pat}$", "$options": "i"}}
            return {col: val}
        else:
            return {col: val}

    elif isinstance(expr, BooleanClauseList):
        op_name = getattr(expr.operator, "__name__", str(expr.operator))
        compiled_clauses = [compile_criterion(c) for c in expr.clauses]
        if op_name == "or_":
            return {"$or": compiled_clauses}
        else:
            return {"$and": compiled_clauses}

    elif isinstance(expr, UnaryExpression):
        op_name = getattr(expr.operator, "__name__", str(expr.operator))
        elem = expr.element
        if op_name in ("inv", "not_"):
            if isinstance(elem, BinaryExpression):
                inner = compile_criterion(elem)
                # Invert the inner binary expression
                for k, v in list(inner.items()):
                    if isinstance(v, dict):
                        if "$in" in v:
                            return {k: {"$nin": v["$in"]}}
                        if "$nin" in v:
                            return {k: {"$in": v["$nin"]}}
                        if "$ne" in v:
                            return {k: v["$ne"]}
                    else:
                        return {k: {"$ne": v}}
                return {"$nor": [inner]}
            elif hasattr(elem, "key"):
                return {_get_column_name(elem): False}
            return {"$nor": [compile_criterion(elem)]}
        elif hasattr(elem, "key"):
            return {_get_column_name(elem): True}

    elif hasattr(expr, "key"):
        # Plain boolean column in filter, e.g. .filter(Message.is_deleted)
        return {_get_column_name(expr): True}

    return {}


def merge_criteria(*criteria: Dict[str, Any]) -> Dict[str, Any]:
    """Merges multiple criterion dictionaries into a unified MongoDB filter."""
    result: Dict[str, Any] = {}
    and_clauses: List[Dict[str, Any]] = []

    for crit in criteria:
        if not crit:
            continue
        for k, v in crit.items():
            if k in ("$or", "$and", "$nor"):
                and_clauses.append({k: v})
            elif k in result:
                # Key conflict: if both are dicts, attempt merge, otherwise use $and
                curr = result[k]
                if isinstance(curr, dict) and isinstance(v, dict):
                    curr.update(v)
                else:
                    and_clauses.append({k: v})
            else:
                result[k] = v

    if and_clauses:
        if result:
            and_clauses.append(result)
        return {"$and": and_clauses}

    return result


def doc_to_model(model_cls: Any, doc: Optional[Dict[str, Any]], session: 'MongoSession') -> Optional[Any]:
    """Hydrates an instance of a SQLAlchemy model from a MongoDB document."""
    if doc is None:
        return None

    # Check session identity map
    doc_id = doc.get("id", doc.get("_id"))
    cache_key = (model_cls, doc_id)
    if cache_key in session._identity_map:
        cached = session._identity_map[cache_key]
        curr_doc = model_to_doc(cached)
        if curr_doc == getattr(cached, "_mongo_snapshot", None):
            for k, v in doc.items():
                if k == "_id":
                    continue
                if isinstance(v, datetime) and v.tzinfo is None:
                    v = v.replace(tzinfo=timezone.utc)
                setattr(cached, k, v)
            cached._mongo_snapshot = model_to_doc(cached)
        return cached

    instance = model_cls()
    for k, v in doc.items():
        if k == "_id":
            continue
        if isinstance(v, datetime) and v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        setattr(instance, k, v)

    instance._mongo_session = session
    instance._mongo_persisted = True
    instance._mongo_doc_id = doc_id
    instance._mongo_snapshot = model_to_doc(instance)
    session._identity_map[cache_key] = instance
    return instance


def model_to_doc(instance: Any) -> Dict[str, Any]:
    """Serializes a SQLAlchemy model instance to a MongoDB document dictionary."""
    doc: Dict[str, Any] = {}
    table = getattr(instance, "__table__", None)
    if table is not None:
        for col in table.columns:
            val = getattr(instance, col.name, None)
            if isinstance(val, enum.Enum):
                val = val.value
            elif isinstance(val, decimal.Decimal):
                val = float(val)
            elif isinstance(val, datetime):
                if val.tzinfo is None:
                    val = val.replace(tzinfo=timezone.utc)
                else:
                    val = val.astimezone(timezone.utc)
            doc[col.name] = val
    else:
        for k, v in instance.__dict__.items():
            if not k.startswith("_"):
                if isinstance(v, enum.Enum):
                    v = v.value
                elif isinstance(v, decimal.Decimal):
                    v = float(v)
                elif isinstance(v, datetime):
                    if v.tzinfo is None:
                        v = v.replace(tzinfo=timezone.utc)
                    else:
                        v = v.astimezone(timezone.utc)
                doc[k] = v

    if "id" in doc and doc["id"] is not None:
        doc["_id"] = doc["id"]
    return doc


class MongoQuery:
    """SQLAlchemy-compatible Query object backed by MongoDB."""

    def __init__(self, *entities, session: 'MongoSession'):
        self._session = session
        self._entities = entities
        self._criteria: List[Dict[str, Any]] = []
        self._order_by: List[Tuple[str, int]] = []
        self._limit: Optional[int] = None
        self._offset: Optional[int] = None
        self._group_by_cols: List[str] = []

        # Determine target model and projected columns
        self._model_cls: Optional[Any] = None
        self._column_keys: List[str] = []
        self._is_func_count: bool = False

        if entities:
            first = entities[0]
            if isinstance(first, type):
                self._model_cls = first
                self._collection_name = getattr(first, "__tablename__", None)
            elif isinstance(first, InstrumentedAttribute):
                self._model_cls = getattr(first, "class_", None)
                if self._model_cls:
                    self._collection_name = getattr(self._model_cls, "__tablename__", None)
                elif hasattr(first, "table") and first.table is not None:
                    self._collection_name = first.table.name
                self._column_keys = [_get_column_name(e) for e in entities if isinstance(e, InstrumentedAttribute)]
            elif isinstance(first, Function):
                # e.g. func.count(Report.id)
                self._is_func_count = True
                for arg in getattr(first, "clauses", []):
                    if hasattr(arg, "class_") and arg.class_:
                        self._model_cls = arg.class_
                        self._collection_name = getattr(arg.class_, "__tablename__", None)
                        break
                    elif hasattr(arg, "table") and arg.table is not None:
                        self._collection_name = arg.table.name
                        break

            if not self._collection_name:
                for ent in entities:
                    if hasattr(ent, "class_") and ent.class_:
                        self._model_cls = ent.class_
                        self._collection_name = getattr(ent.class_, "__tablename__", None)
                        break
                    elif hasattr(ent, "table") and ent.table is not None:
                        self._collection_name = ent.table.name
                        break
                    elif isinstance(ent, Function):
                        for arg in getattr(ent, "clauses", []):
                            if hasattr(arg, "class_") and arg.class_:
                                self._model_cls = arg.class_
                                self._collection_name = getattr(arg.class_, "__tablename__", None)
                                break
                            elif hasattr(arg, "table") and arg.table is not None:
                                self._collection_name = arg.table.name
                                break

    @property
    def collection(self) -> Collection:
        if not self._collection_name:
            raise ValueError(f"Cannot determine collection for query entities: {self._entities}")
        db = get_mongo_db()
        return db[self._collection_name]

    def filter(self, *criteria) -> 'MongoQuery':
        for crit in criteria:
            compiled = compile_criterion(crit)
            if compiled:
                self._criteria.append(compiled)
        return self

    def filter_by(self, **kwargs) -> 'MongoQuery':
        for k, v in kwargs.items():
            if isinstance(v, enum.Enum):
                v = v.value
            self._criteria.append({k: v})
        return self

    def order_by(self, *criteria) -> 'MongoQuery':
        for crit in criteria:
            if isinstance(crit, UnaryExpression):
                col = _get_column_name(crit.element)
                mod = getattr(crit, "modifier", None)
                direction = pymongo.DESCENDING if str(mod).lower().startswith("desc") or "desc" in str(crit).lower() else pymongo.ASCENDING
                self._order_by.append((col, direction))
            elif isinstance(crit, str):
                self._order_by.append((crit, pymongo.ASCENDING))
            else:
                col = _get_column_name(crit)
                direction = pymongo.DESCENDING if "desc" in str(crit).lower() else pymongo.ASCENDING
                self._order_by.append((col, direction))
        return self

    def with_for_update(self, **kwargs) -> 'MongoQuery':
        return self

    def limit(self, limit: int) -> 'MongoQuery':
        self._limit = limit
        return self

    def offset(self, offset: int) -> 'MongoQuery':
        self._offset = offset
        return self

    def group_by(self, *cols) -> 'MongoQuery':
        self._group_by_cols = [_get_column_name(c) for c in cols]
        return self

    def _get_filter_dict(self) -> Dict[str, Any]:
        return merge_criteria(*self._criteria)

    def all(self) -> List[Any]:
        filter_dict = self._get_filter_dict()

        # Handle aggregate group_by queries (e.g. PollVote.option_id, func.count(PollVote.id))
        if self._group_by_cols:
            pipeline: List[Dict[str, Any]] = []
            if filter_dict:
                pipeline.append({"$match": filter_dict})

            group_key = self._group_by_cols[0]
            pipeline.append({
                "$group": {
                    "_id": f"${group_key}",
                    "count": {"$sum": 1}
                }
            })
            if self._order_by:
                pipeline.append({"$sort": dict(self._order_by)})

            cursor = self.collection.aggregate(pipeline)
            return [RowTuple((doc["_id"], doc["count"]), keys=[group_key, "count"]) for doc in cursor]

        # Plain queries
        cursor = self.collection.find(filter_dict)
        if self._order_by:
            cursor = cursor.sort(self._order_by)
        if self._offset:
            cursor = cursor.skip(self._offset)
        if self._limit:
            cursor = cursor.limit(self._limit)

        results = []
        if self._column_keys:
            # Column projection query, e.g. db.query(Block.blocker_id)
            for doc in cursor:
                vals = [doc.get(k) for k in self._column_keys]
                results.append(RowTuple(vals, keys=self._column_keys))
        else:
            for doc in cursor:
                obj = doc_to_model(self._model_cls, doc, self._session)
                if obj is not None:
                    results.append(obj)
        return results

    def first(self) -> Optional[Any]:
        saved_limit = self._limit
        self._limit = 1
        items = self.all()
        self._limit = saved_limit
        return items[0] if items else None

    def count(self) -> int:
        filter_dict = self._get_filter_dict()
        return self.collection.count_documents(filter_dict)

    def scalar(self) -> Any:
        filter_dict = self._get_filter_dict()
        if self._is_func_count or (self._entities and isinstance(self._entities[0], Function)):
            return self.collection.count_documents(filter_dict)
        first_item = self.first()
        if first_item is None:
            return None
        if isinstance(first_item, (tuple, RowTuple)):
            return first_item[0]
        return first_item

    def update(self, values: Dict[str, Any], synchronize_session=None) -> int:
        filter_dict = self._get_filter_dict()
        clean_values: Dict[str, Any] = {}
        for k, v in values.items():
            if isinstance(v, enum.Enum):
                v = v.value
            elif isinstance(v, decimal.Decimal):
                v = float(v)
            elif isinstance(v, datetime):
                if v.tzinfo is None:
                    v = v.replace(tzinfo=timezone.utc)
                else:
                    v = v.astimezone(timezone.utc)
            clean_values[k] = v
        result = self.collection.update_many(filter_dict, {"$set": clean_values})
        return result.modified_count

    def delete(self, synchronize_session=None) -> int:
        filter_dict = self._get_filter_dict()
        result = self.collection.delete_many(filter_dict)
        return result.deleted_count


class MongoSession:
    """SQLAlchemy-compatible Session object backed by MongoDB."""

    def __init__(self):
        ensure_relationships_initialized()
        self._pending_adds: List[Any] = []
        self._pending_deletes: List[Any] = []
        self._identity_map: Dict[Tuple[Any, Any], Any] = {}
        self._flushed_writes: List[Tuple[str, int]] = []

    def query(self, *entities) -> MongoQuery:
        return MongoQuery(*entities, session=self)

    def add(self, instance: Any) -> None:
        if instance not in self._pending_adds:
            self._pending_adds.append(instance)
        instance._mongo_session = self

        # Cascade add related model instances directly attached
        mapper = getattr(instance, "__mapper__", None)
        if mapper:
            for rel in mapper.relationships:
                rel_val = instance.__dict__.get(rel.key)
                if rel_val is not None:
                    if isinstance(rel_val, (list, tuple)):
                        for child in rel_val:
                            if hasattr(child, "__tablename__") and child not in self._pending_adds:
                                self.add(child)
                    elif hasattr(rel_val, "__tablename__") and rel_val not in self._pending_adds:
                        self.add(rel_val)

    def add_all(self, instances: Sequence[Any]) -> None:
        for instance in instances:
            self.add(instance)

    def delete(self, instance: Any) -> None:
        if instance not in self._pending_deletes:
            self._pending_deletes.append(instance)

    def commit(self) -> None:
        self.flush()
        self._flushed_writes.clear()

    def flush(self) -> None:
        db = get_mongo_db()

        try:
            # Handle deletes first
            for instance in list(self._pending_deletes):
                coll_name = getattr(instance, "__tablename__", None)
                doc_id = getattr(instance, "id", None)
                if coll_name and doc_id is not None:
                    db[coll_name].delete_one({"_id": doc_id})
                    cache_key = (type(instance), doc_id)
                    self._identity_map.pop(cache_key, None)
            self._pending_deletes.clear()

            # Pass 0: cascade add any newly attached relationships
            for instance in list(self._pending_adds):
                mapper = getattr(instance, "__mapper__", None)
                if mapper:
                    for rel in mapper.relationships:
                        rel_val = instance.__dict__.get(rel.key)
                        if rel_val is not None:
                            if isinstance(rel_val, (list, tuple)):
                                for child in rel_val:
                                    if hasattr(child, "__tablename__") and child not in self._pending_adds:
                                        self.add(child)
                            elif hasattr(rel_val, "__tablename__") and rel_val not in self._pending_adds:
                                self.add(rel_val)

            # Pass 1: apply column defaults and assign auto-increment IDs
            now_utc = datetime.now(timezone.utc)
            for instance in self._pending_adds:
                coll_name = getattr(instance, "__tablename__", None)
                if not coll_name:
                    continue

                table = getattr(instance, "__table__", None)
                if table is not None:
                    for col in table.columns:
                        curr_val = getattr(instance, col.name, None)
                        if curr_val is None:
                            if col.default is not None and getattr(col.default, "arg", None) is not None:
                                arg = col.default.arg
                                setattr(instance, col.name, arg() if callable(arg) else arg)
                            elif col.server_default is not None or col.name in ("created_at", "updated_at"):
                                setattr(instance, col.name, now_utc)

                if getattr(instance, "id", None) is None:
                    next_id = get_next_id(coll_name)
                    setattr(instance, "id", next_id)
                    instance._mongo_persisted = True
                    instance._mongo_doc_id = next_id

            # Pass 2: synchronize foreign keys between parent and child references
            for instance in self._pending_adds:
                mapper = getattr(instance, "__mapper__", None)
                if mapper:
                    for rel in mapper.relationships:
                        if not rel.synchronize_pairs:
                            continue
                        rel_val = instance.__dict__.get(rel.key)
                        if rel_val is None:
                            continue

                        col_a, col_b = rel.synchronize_pairs[0]
                        if col_a.primary_key:
                            src_col, dst_col = col_a, col_b
                        else:
                            src_col, dst_col = col_b, col_a

                        items = rel_val if isinstance(rel_val, (list, tuple)) else [rel_val]
                        for related_obj in items:
                            if not hasattr(related_obj, "__tablename__"):
                                continue
                            if src_col.table == getattr(instance, "__table__", None):
                                src_val = getattr(instance, src_col.key, None)
                                if src_val is not None:
                                    setattr(related_obj, dst_col.key, src_val)
                            elif dst_col.table == getattr(instance, "__table__", None):
                                src_val = getattr(related_obj, src_col.key, None)
                                if src_val is not None:
                                    setattr(instance, dst_col.key, src_val)

            # Pass 3: write to MongoDB
            for instance in list(self._pending_adds):
                coll_name = getattr(instance, "__tablename__", None)
                if not coll_name:
                    continue
                instance_id = getattr(instance, "id", None)
                doc = model_to_doc(instance)
                db[coll_name].replace_one({"_id": instance_id}, doc, upsert=True)
                instance._mongo_persisted = True
                instance._mongo_doc_id = instance_id
                self._identity_map[(type(instance), instance_id)] = instance
                self._flushed_writes.append((coll_name, instance_id))

            self._pending_adds.clear()

            # Also persist any modified tracked instances in identity map (dirty checking)
            for (cls, doc_id), instance in list(self._identity_map.items()):
                if instance in self._pending_deletes:
                    continue
                coll_name = getattr(instance, "__tablename__", None)
                if coll_name and doc_id is not None:
                    curr_doc = model_to_doc(instance)
                    snapshot = getattr(instance, "_mongo_snapshot", None)
                    if snapshot is None or curr_doc != snapshot:
                        db[coll_name].replace_one({"_id": doc_id}, curr_doc, upsert=True)
                        instance._mongo_snapshot = curr_doc

        except (pymongo.errors.DuplicateKeyError, pymongo.errors.BulkWriteError) as exc:
            raise IntegrityError(f"Unique constraint violation: {exc}", None, exc) from exc

    def rollback(self) -> None:
        db = get_mongo_db()
        for coll_name, doc_id in self._flushed_writes:
            try:
                db[coll_name].delete_one({"_id": doc_id})
                for key in list(self._identity_map.keys()):
                    if key[1] == doc_id:
                        self._identity_map.pop(key, None)
            except Exception:
                pass
        self._flushed_writes.clear()
        self._pending_adds.clear()
        self._pending_deletes.clear()

    def refresh(self, instance: Any) -> None:
        coll_name = getattr(instance, "__tablename__", None)
        doc_id = getattr(instance, "id", None)
        if coll_name and doc_id is not None:
            db = get_mongo_db()
            doc = db[coll_name].find_one({"_id": doc_id})
            if doc:
                for k, v in doc.items():
                    if k == "_id":
                        continue
                    if isinstance(v, datetime) and v.tzinfo is None:
                        v = v.replace(tzinfo=timezone.utc)
                    setattr(instance, k, v)

    def expire_all(self) -> None:
        self._identity_map.clear()

    def expire(self, instance: Any) -> None:
        doc_id = getattr(instance, "id", None)
        if doc_id is not None:
            self._identity_map.pop((type(instance), doc_id), None)

    def close(self) -> None:
        self._pending_adds.clear()
        self._pending_deletes.clear()
        self._identity_map.clear()
        self._flushed_writes.clear()


class MongoRelDescriptor:
    """Transparent lazy-loading descriptor for SQLAlchemy relationships backed by MongoDB."""

    def __init__(self, original_desc: Any, key: str, target_cls: Any, uselist: bool, local_key: str, remote_key: str, order_by_key: Optional[str] = None, back_populates: Optional[str] = None):
        self.original = original_desc
        self.key = key
        self.target_cls = target_cls
        self.uselist = uselist
        self.local_key = local_key
        self.remote_key = remote_key
        self.order_by_key = order_by_key
        self.back_populates = back_populates

    def __get__(self, instance: Any, owner: Optional[Any] = None) -> Any:
        if instance is None:
            return self.original

        # If already cached and not None, return it
        val = instance.__dict__.get(self.key)
        if val is not None:
            return val

        session = getattr(instance, "_mongo_session", None)
        if session is None:
            session = MongoSession()

        local_val = getattr(instance, self.local_key, None)
        if local_val is not None:
            q = session.query(self.target_cls).filter_by(**{self.remote_key: local_val})
            if self.order_by_key:
                q = q.order_by(self.order_by_key)
            val = q.all() if self.uselist else q.first()
            instance.__dict__[self.key] = val
            return val

        # Fallback to default SQLAlchemy descriptor behavior
        try:
            return self.original.__get__(instance, owner)
        except Exception:
            return [] if self.uselist else None

    def __set__(self, instance: Any, value: Any) -> None:
        instance.__dict__[self.key] = value
        if value is not None and self.back_populates:
            try:
                if hasattr(value, "__dict__"):
                    value.__dict__[self.back_populates] = instance
                    sess = getattr(instance, "_mongo_session", None) or getattr(value, "_mongo_session", None)
                    if sess is not None:
                        sess.add(instance)
                        sess.add(value)
            except Exception:
                pass


def init_mongo_relationships(base_cls: Any) -> None:
    """Wires MongoDB-aware lazy loaders onto all SQLAlchemy relationships."""
    for cls in base_cls.__subclasses__():
        mapper = getattr(cls, "__mapper__", None)
        if not mapper:
            continue
        for rel in mapper.relationships:
            if not rel.synchronize_pairs:
                continue
            l, r = rel.synchronize_pairs[0]
            if getattr(l, "table", None) == getattr(cls, "__table__", None):
                local_key = l.key
                remote_key = r.key
            else:
                local_key = r.key
                remote_key = l.key

            target_cls = rel.entity.class_
            order_by_key = None
            if rel.order_by:
                for ob in rel.order_by:
                    if hasattr(ob, "key"):
                        order_by_key = ob.key
                        break

            back_populates = getattr(rel, "back_populates", None)

            original_desc = getattr(cls, rel.key)
            # Only wrap if not already wrapped
            if not isinstance(original_desc, MongoRelDescriptor):
                wrapped = MongoRelDescriptor(
                    original_desc=original_desc,
                    key=rel.key,
                    target_cls=target_cls,
                    uselist=rel.uselist,
                    local_key=local_key,
                    remote_key=remote_key,
                    order_by_key=order_by_key,
                    back_populates=back_populates
                )
                setattr(cls, rel.key, wrapped)


_relationships_initialized = False


def ensure_mongo_indexes():
    """Ensures all necessary unique and query indexes exist in MongoDB."""
    db = get_mongo_db()
    try:
        db["users"].create_index("email", unique=True)
        db["profiles"].create_index("username", unique=True)
        db["profiles"].create_index("user_id", unique=True)
        db["sessions"].create_index("session_token", unique=True)
        db["sessions"].create_index("user_id")
        db["sessions"].create_index("expires_at")
        db["rooms"].create_index("room_code", unique=True)
        db["rooms"].create_index("status")
        db["rooms"].create_index("expires_at")
        db["rooms"].create_index("creator_id")
        db["room_members"].create_index([("room_id", 1), ("user_id", 1)], unique=True)
        db["room_members"].create_index([("room_id", 1), ("is_active", 1)])
        db["messages"].create_index([("room_id", 1), ("created_at", 1)])
        db["messages"].create_index([("room_id", 1), ("is_deleted", 1)])
        db["message_attachments"].create_index("storage_filename", unique=True)
        db["message_attachments"].create_index("room_id")
        db["message_attachments"].create_index("message_id")
        db["message_attachments"].create_index("uploader_id")
        db["message_reactions"].create_index([("message_id", 1), ("user_id", 1)], unique=True)
        db["polls"].create_index("room_id")
        db["polls"].create_index("creator_id")
        db["poll_options"].create_index("poll_id")
        db["poll_votes"].create_index([("poll_id", 1), ("user_id", 1)], unique=True)
        db["poll_votes"].create_index([("poll_id", 1), ("option_id", 1)])
        db["reports"].create_index([("room_id", 1), ("reporter_id", 1), ("reported_user_id", 1), ("message_id", 1)], unique=True)
        db["reports"].create_index([("reported_user_id", 1), ("room_id", 1), ("status", 1)])
        db["restrictions"].create_index([("user_id", 1), ("room_id", 1), ("is_active", 1), ("expires_at", 1)])
        db["blocks"].create_index([("blocker_id", 1), ("blocked_id", 1), ("room_id", 1)], unique=True)
        db["moderation_actions"].create_index("target_user_id")
    except Exception as exc:
        logger.warning(f"Error ensuring MongoDB indexes: {exc}")


def ensure_relationships_initialized():
    global _relationships_initialized
    if not _relationships_initialized:
        try:
            import app.models  # noqa: F401
            from app.database import Base
            init_mongo_relationships(Base)
            ensure_mongo_indexes()
            _relationships_initialized = True
        except Exception:
            pass
