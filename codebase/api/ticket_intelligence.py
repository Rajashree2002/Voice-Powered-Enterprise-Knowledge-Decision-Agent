"""
api/ticket_intelligence.py  —  Ticket Intelligence Layer

Adds on top of existing TicketRetriever:
  - Known Issue Detection (cluster similar tickets by subject keywords)
  - Resolution Mining (find most common resolution for a symptom)
  - Resolution Frequency stats
  - Related ticket suggestions
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from typing import Dict, List, Optional

from sqlalchemy import create_engine, text

from configs.settings import get_settings
from api.access_control import access_parameters, TICKET_VISIBLE

logger = logging.getLogger(__name__)
settings = get_settings()


class TicketIntelligence:
    """
    Layered ticket analysis on top of PostgreSQL tickets table.
    Mines patterns from the existing 2000+ ticket corpus.
    """

    def __init__(self, db_url: Optional[str] = None):
        self.engine = create_engine(db_url or settings.postgres_url)

    def find_known_issue(self, query: str, category: str = None, *, user_roles=None) -> Optional[Dict]:
        """
        Check if query matches a known recurring issue.
        Returns the most common resolution if found.
        """
        # Extract key symptom words from query
        symptoms = self._extract_symptoms(query)
        if not symptoms:
            return None

        with self.engine.connect() as conn:
            # Find tickets matching symptom keywords via full-text search
            sql = text(
                "SELECT ticket_id, subject, description, resolution, priority, category, status "
                "FROM tickets "
                "WHERE fts_vector @@ plainto_tsquery('english', :query) "
                + f"AND {TICKET_VISIBLE} "
                + ("AND category = :cat " if category else "")
                + "ORDER BY ts_rank(fts_vector, plainto_tsquery('english', :query)) DESC "
                "LIMIT 20"
            )
            params = {"query": " ".join(symptoms), **access_parameters(user_roles)}
            if category:
                params["cat"] = category

            rows = [dict(r._mapping) for r in conn.execute(sql, params)]

        if not rows:
            return None

        # Mine most common resolution
        resolutions = [r["resolution"] for r in rows if r.get("resolution")]
        resolved_count = len(resolutions)
        total_count = len(rows)

        if not resolutions:
            return {
                "found": True,
                "ticket_count": total_count,
                "resolution_rate": 0.0,
                "common_resolution": None,
                "similar_tickets": rows[:5],
                "categories": self._count_categories(rows),
            }

        # Find most common resolution pattern
        common_resolution = self._find_common_resolution(resolutions)
        resolution_rate = resolved_count / total_count if total_count else 0

        return {
            "found": True,
            "ticket_count": total_count,
            "resolved_count": resolved_count,
            "resolution_rate": round(resolution_rate, 2),
            "common_resolution": common_resolution,
            "similar_tickets": rows[:5],
            "categories": self._count_categories(rows),
            "priorities": self._count_priorities(rows),
        }

    def get_resolution_stats(self, category: str, *, user_roles=None) -> Dict:
        """Get resolution statistics for a ticket category."""
        with self.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT status, COUNT(*) as count "
                "FROM tickets WHERE category = :cat "
                f"AND {TICKET_VISIBLE} "
                "GROUP BY status"
            ), {"cat": category, **access_parameters(user_roles)})
            status_counts = {r.status: r.count for r in rows}

            total = sum(status_counts.values())
            resolved = status_counts.get("resolved", 0) + status_counts.get("closed", 0)

            return {
                "category": category,
                "total": total,
                "resolved": resolved,
                "resolution_rate": round(resolved / total, 2) if total else 0,
                "status_breakdown": status_counts,
            }

    def search_tickets(
        self,
        query: str,
        category: str = None,
        priority: str = None,
        limit: int = 10,
        *, user_roles=None,
    ) -> Dict:
        """
        Enhanced ticket search: FTS + intelligence overlay.
        Returns tickets + known issue context if found.
        """
        with self.engine.connect() as conn:
            base_sql = (
                "SELECT ticket_id, subject, description, priority, category, "
                "status, resolution, created_at, "
                "ts_rank(fts_vector, plainto_tsquery('english', :q)) as rank "
                "FROM tickets "
                "WHERE (fts_vector @@ plainto_tsquery('english', :q) OR UPPER(ticket_id) = UPPER(:q)) "
                f"AND {TICKET_VISIBLE} "
            )
            params = {"q": query, "limit": limit, **access_parameters(user_roles)}
            filters = []
            if category:
                filters.append("AND category = :cat")
                params["cat"] = category
            if priority:
                filters.append("AND priority = :priority")
                params["priority"] = priority

            sql = text(base_sql + " ".join(filters) + " ORDER BY (UPPER(ticket_id) = UPPER(:q)) DESC, rank DESC LIMIT :limit")
            tickets = [dict(r._mapping) for r in conn.execute(sql, params)]

        # Overlay known issue intelligence
        known_issue = self.find_known_issue(query, category, user_roles=user_roles)

        return {
            "tickets": tickets,
            "total_found": len(tickets),
            "known_issue": known_issue,
            "query": query,
        }

    def get_recent_tickets(self, limit: int = 10, category: str = None, *, user_roles=None) -> List[Dict]:
        """Get most recent tickets, optionally filtered by category."""
        with self.engine.connect() as conn:
            if category:
                rows = conn.execute(text(
                    "SELECT ticket_id, subject, priority, category, status, created_at "
                    f"FROM tickets WHERE category = :cat AND {TICKET_VISIBLE} ORDER BY created_at DESC LIMIT :limit"
                ), {"cat": category, "limit": limit, **access_parameters(user_roles)})
            else:
                rows = conn.execute(text(
                    "SELECT ticket_id, subject, priority, category, status, created_at "
                    f"FROM tickets WHERE {TICKET_VISIBLE} ORDER BY created_at DESC LIMIT :limit"
                ), {"limit": limit, **access_parameters(user_roles)})
            return [dict(r._mapping) for r in rows]

    def get_category_breakdown(self, *, user_roles=None) -> List[Dict]:
        """Aggregate ticket counts by category for dashboard."""
        with self.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT category, COUNT(*) as total, "
                "SUM(CASE WHEN status IN ('resolved','closed') THEN 1 ELSE 0 END) as resolved "
                f"FROM tickets WHERE {TICKET_VISIBLE} GROUP BY category ORDER BY total DESC LIMIT 10"
            ), access_parameters(user_roles))
            return [dict(r._mapping) for r in rows]

    def get_total_count(self, *, user_roles=None) -> int:
        with self.engine.connect() as conn:
            result = conn.execute(text(f"SELECT COUNT(*) FROM tickets WHERE {TICKET_VISIBLE}"), access_parameters(user_roles))
            return result.scalar() or 0

    def get_page(self, query='', category=None, priority=None, page=1, page_size=20, *, user_roles=None):
        query = query.strip()
        clauses = [TICKET_VISIBLE]
        params = access_parameters(user_roles)
        if query:
            params['q'] = query
        for key, value in [('category', category), ('priority', priority)]:
            if value:
                clauses.append(f'{key}=:{key}')
                params[key] = value
        base_where = ' AND '.join(clauses)
        match_type = 'all'
        with self.engine.connect() as conn:
            exact = "(LOWER(ticket_id)=LOWER(:q) OR LOWER(TRIM(subject))=LOWER(:q))"
            exact_count = conn.execute(text(f'SELECT COUNT(*) FROM tickets WHERE {base_where} AND {exact}'),params).scalar() if query else 0
            if exact_count:
                match_type = 'exact'
                where = f'{base_where} AND {exact}'
                total = exact_count
            else:
                match_type = 'keywords' if query else 'all'
                search = "(fts_vector @@ plainto_tsquery('english', :q) OR POSITION(LOWER(:q) IN LOWER(subject))>0)"
                where = base_where + (f' AND {search}' if query else '')
                total = conn.execute(text(f'SELECT COUNT(*) FROM tickets WHERE {where}'), params).scalar() or 0
            total_pages = (total + page_size - 1) // page_size
            page = min(page, max(1, total_pages))
            params.update(limit=page_size, offset=(page-1)*page_size)
            order = "ts_rank(fts_vector, plainto_tsquery('english', :q)) DESC," if query else ''
            rows = conn.execute(text('SELECT ticket_id,subject,description,priority,category,status,resolution,'
                f'requester_email,created_at,resolved_at FROM tickets WHERE {where} '
                f'ORDER BY {order} created_at DESC NULLS LAST,ticket_id LIMIT :limit OFFSET :offset'), params)
            tickets = [dict(row._mapping) for row in rows]
        return {'tickets':tickets, 'total':total, 'page':page, 'page_size':page_size, 'total_pages':total_pages,
                'match_type':match_type}

    # ── Private helpers ────────────────────────────────────────────────────────
    def _extract_symptoms(self, query: str) -> List[str]:
        """Extract meaningful symptom words from query for matching."""
        stop = {"the", "a", "an", "is", "are", "was", "were", "i", "my", "our",
                "can", "cant", "cannot", "not", "have", "has", "been", "for",
                "with", "about", "when", "how", "what", "why", "where", "please",
                "help", "issue", "problem", "error"}
        words = re.findall(r'\b[a-z]{3,}\b', query.lower())
        return [w for w in words if w not in stop][:8]

    def _find_common_resolution(self, resolutions: List[str]) -> str:
        """Find the most representative resolution text."""
        if not resolutions:
            return ""
        # Use the shortest non-trivial resolution as representative
        # (short = likely actionable summary)
        candidates = [r for r in resolutions if 20 < len(r) < 500]
        if not candidates:
            return resolutions[0][:300]
        # Return most common short resolution
        return sorted(candidates, key=len)[0]

    def _count_categories(self, tickets: List[Dict]) -> Dict[str, int]:
        return dict(Counter(t.get("category", "Unknown") for t in tickets))

    def _count_priorities(self, tickets: List[Dict]) -> Dict[str, int]:
        return dict(Counter(t.get("priority", "Unknown") for t in tickets))
