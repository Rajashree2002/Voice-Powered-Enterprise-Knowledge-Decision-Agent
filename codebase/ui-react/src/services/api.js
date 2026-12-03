// src/services/api.js  —  All API calls to FastAPI backend

const BASE = '/api'

function authHeaders() {
  const token = localStorage.getItem('ekc_token')
  return token ? { Authorization: `Bearer ${token}` } : {}
}

async function request(path, options = {}, readResponse = response => response.json()) {
  const headers = { 'Content-Type': 'application/json', ...authHeaders(), ...options.headers }
  const sentToken = headers.Authorization?.startsWith('Bearer ') ? headers.Authorization.slice(7) : null
  const res = await fetch(`${BASE}${path}`, {
    ...options,
    headers,
  })
  const sharingChallenge = res.status === 401 && /^Basic\b/i.test(res.headers.get('WWW-Authenticate') || '')
  if (sharingChallenge) {
    throw new Error('Sharing access needs to be renewed. Reload this page and enter the sharing credentials.')
  }
  // A stale/no-token request or a failed login must not clear a newer session.
  if (res.status === 401 && path !== '/auth/login' && sentToken && localStorage.getItem('ekc_token') === sentToken) {
    localStorage.removeItem('ekc_token')
    localStorage.removeItem('ekc_user')
    if (!window.location.pathname.startsWith('/login')) {
      window.location.href = '/login'
    }
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }))
    throw new Error(err.detail || `HTTP ${res.status}`)
  }
  return readResponse(res)
}

export const api = {
  // ── Auth ────────────────────────────────────────────────────────────────────
  login: (body) => request('/auth/login', { method: 'POST', body: JSON.stringify(body) }),
  ssoCallback: (body) => request('/auth/sso/callback', { method: 'POST', body: JSON.stringify(body) }),

  // ── Status ──────────────────────────────────────────────────────────────────
  status: () => request('/status'),

  // ── Chat ────────────────────────────────────────────────────────────────────
  chat: (body) => request('/chat', { method: 'POST', body: JSON.stringify(body) }),
  notifications: (filters, signal) => request(`/notifications?${new URLSearchParams(filters)}`, { signal }),
  unreadNotifications: () => request('/notifications/unread-count'),
  setNotificationRead: (id, read) => request(`/notifications/${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify({ read }),
  }),
  submitTicket: body => request('/tickets', { method: 'POST', body: JSON.stringify(body) }),
  ticketDetail: id => request(`/tickets/detail/${encodeURIComponent(id)}`),
  myTickets: page => request(`/tickets/mine?page=${page}`),
  voiceReference: (docId, page, signal) =>
    request(`/voice/references/${docId}/${page}`, { signal }, response => response.blob()),
  maintenanceTasks: (status, page, assignee, task) =>
    request(`/maintenance/tasks?${new URLSearchParams({ status, page, ...(assignee ? { assignee } : {}), ...(task ? { task } : {}) })}`),
  maintenanceAssignees: () => request('/maintenance/assignees'),
  saveMaintenanceTask: (task, id) => request(`/maintenance/tasks${id ? `/${id}` : ''}`, {
    method: id ? 'PUT' : 'POST', body: JSON.stringify(task),
  }),
  updateMaintenanceTask: (id, action, completionNote) => request(`/maintenance/tasks/${id}`, {
    method: 'PATCH', body: JSON.stringify({ action, completion_note: completionNote }),
  }),
  maintenanceTaskHistory: id => request(`/maintenance/tasks/${id}/updates`),
  reviewMaintenanceTask: (id, requestId, decision, note) => request(`/maintenance/tasks/${id}/updates/${requestId}`, {
    method: 'PATCH', body: JSON.stringify({ decision, note }),
  }),
  maintenanceWorkOrders: page => request(`/maintenance/work-orders?page=${page}`),
  getModels: () => request('/models'),
  agentChat: (body) => request('/agent/chat', { method: 'POST', body: JSON.stringify(body) }),
  plantKnowledgeDrafts: () => request('/plant/knowledge-drafts'),
  reviewPlantKnowledgeDraft: (id, status) =>
    request(`/plant/knowledge-drafts/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) }),
  exportPlantKnowledgeDraft: async id => {
    const response = await fetch(`${BASE}/plant/knowledge-drafts/${id}/export`, { headers: authHeaders() })
    if (!response.ok) throw new Error('Could not export the approved draft.')
    return response.blob()
  },

  // ── Repositories ────────────────────────────────────────────────────────────
  getRepositories: () => request('/repositories'),
  getRepoDocuments: (name, limit = 50) => request(`/repositories/${name}/documents?limit=${limit}`),

  // ── Documents ───────────────────────────────────────────────────────────────
  getDocuments: (repository = null, limit = 100) =>
    request(`/documents?limit=${limit}${repository ? `&repository=${repository}` : ''}`),
  getDocument: (docId) => request(`/documents/${docId}`),
  updateDocument: (docId, body) => request(`/documents/${docId}`, { method: 'PATCH', body: JSON.stringify(body) }),
  // Fetches the original uploaded file as a Blob (auth header required, so a
  // plain <a href> can't be used directly). Caller turns this into an
  // object URL — see DocumentDetail.jsx's `openDocumentFile`.
  getDocumentFile: async (docId) => {
    const res = await fetch(`${BASE}/documents/${docId}/file`, { headers: authHeaders() })
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }))
      throw new Error(err.detail || `HTTP ${res.status}`)
    }
    return res.blob()
  },

  ingestFile: (formData) =>
    fetch(`${BASE}/ingest/file`, { method: 'POST', headers: authHeaders(), body: formData })
      .then(r => r.json()),

  // ── Ingestion job tracking (bulk upload, progress polling, cancellation) ──
  ingestBulk: (formData) =>
    fetch(`${BASE}/ingest/bulk`, { method: 'POST', headers: authHeaders(), body: formData })
      .then(r => r.json()),
  ingestBulkZip: (formData) =>
    fetch(`${BASE}/ingest/bulk/zip`, { method: 'POST', headers: authHeaders(), body: formData })
      .then(r => r.json()),
  getIngestJob: (jobId) => request(`/ingest/jobs/${jobId}`),
  listIngestJobs: (batchId = null, limit = 50) => {
    const params = new URLSearchParams({ limit })
    if (batchId) params.append('batch_id', batchId)
    return request(`/ingest/jobs?${params}`)
  },
  cancelIngestJob: (jobId) => request(`/ingest/jobs/${jobId}/cancel`, { method: 'POST' }),
  cancelIngestBatch: (batchId) => request(`/ingest/batches/${batchId}/cancel`, { method: 'POST' }),

  ingestTickets: (formData) =>
    fetch(`${BASE}/ingest/tickets`, { method: 'POST', headers: authHeaders(), body: formData })
      .then(r => r.json()),

  // ── Tickets ─────────────────────────────────────────────────────────────────
  searchTickets: (q, category, priority, limit = 10) => {
    const params = new URLSearchParams({ q, limit })
    if (category) params.append('category', category)
    if (priority) params.append('priority', priority)
    return request(`/tickets/search?${params}`)
  },
  recentTickets: (limit = 20) => request(`/tickets/recent?limit=${limit}`),
  ticketCategories: () => request('/tickets/categories'),
  ticketPage: ({ q = '', category = '', priority = '', page = 1, pageSize = 20 }) =>
    request(`/tickets?${new URLSearchParams({ q, category, priority, page, page_size: pageSize })}`),

  // ── Feedback ─────────────────────────────────────────────────────────────────
  submitFeedback: (body) => request('/feedback', { method: 'POST', body: JSON.stringify(body) }),
  getFeedbackSummary: (days = 7) => request(`/feedback/summary?days=${days}`),

  // ── Analytics ─────────────────────────────────────────────────────────────────
  dashboardMetrics: (days = 7, dateRange) => {
    const params = new URLSearchParams(dateRange || { days })
    return request(`/analytics/dashboard?${params}`)
  },
  evaluationMetrics: (days = 7) => request(`/analytics/evaluation?days=${days}`),

  // ── Knowledge Gaps ───────────────────────────────────────────────────────────
  getKnowledgeGaps: (limit = 20) => request(`/knowledge-gaps?limit=${limit}`),
  resolveGap: (gapId) => request(`/knowledge-gaps/${gapId}/resolve`, { method: 'POST' }),

  // ── Bundles ──────────────────────────────────────────────────────────────────
  listBundles: () => request('/bundles'),
  getBundles: () => request('/bundles'),
  searchBundles: (q) => request(`/bundles/search?q=${encodeURIComponent(q)}`),
  getBundle: (id) => request(`/bundles/${id}`),
  createBundle: (body) => request('/bundles', { method: 'POST', body: JSON.stringify(body) }),
  updateBundle: (id, body) => request(`/bundles/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  pinBundle: (id, pinned) => request(`/bundles/${id}/pin`, { method: 'PATCH', body: JSON.stringify({ pinned }) }),
  applyBundle: (id, chatId) => request(`/bundles/${id}/apply`, { method: 'POST', body: JSON.stringify({ chat_id: chatId }) }),
  deleteBundle: (id) => request(`/bundles/${id}`, { method: 'DELETE' }),

  // ── Help Center ──────────────────────────────────────────────────────────────
  saveIssueDraft: (body) => request('/issues/draft', { method: 'POST', body: JSON.stringify(body) }),
  getIssueDraft: (chatId) => request(`/issues/draft?chat_id=${encodeURIComponent(chatId)}`),
  submitIssue: (chatId) => request('/issues/submit', { method: 'POST', body: JSON.stringify({ chat_id: chatId }) }),
  faqFeedback: (faqId, vote) => request('/faq/feedback', { method: 'POST', body: JSON.stringify({ faq_id: faqId, vote }) }),

  // ── Chat History ─────────────────────────────────────────────────────────────
  listChatSessions: () => request('/chat/sessions'),
  renameChatSession: (id, title) => request(`/chat/sessions/${id}`, { method: 'PATCH', body: JSON.stringify({ title }) }),
  getChatSessionMessages: (sessionId) => request(`/chat/sessions/${sessionId}/messages`),
  updateChatContext: (sessionId, body) => request(`/chat/sessions/${sessionId}/context`, { method: 'POST', body: JSON.stringify(body) }),

  // ── Access Requests ───────────────────────────────────────────────────────────
  myAccessRequests: () => request('/access-requests'),
  accessRequestCatalog: () => request('/access-requests/catalog'),
  allAccessRequests: () => request('/access-requests/all'),
  createAccessRequest: (body) => request('/access-requests', { method: 'POST', body: JSON.stringify(body) }),
  resolveAccessRequest: (id, body) => request(`/access-requests/${id}/resolve`, { method: 'POST', body: JSON.stringify(body) }),

  // ── Audit Log ─────────────────────────────────────────────────────────────────
  auditLogs: (params = {}) => {
    const qs = new URLSearchParams(params).toString()
    return request(`/audit/logs${qs ? `?${qs}` : ''}`)
  },
  auditMetrics: (days = 7) => request(`/audit/metrics?days=${days}`),
  clearKnowledgeBase: (scope = 'all') => request('/admin/clear-knowledge-base', { method: 'POST', body: JSON.stringify({ scope, confirm: true }) }),
  listUsers: () => request('/auth/users'),
  updateUserRoles: (userId, body) => request(`/auth/users/${userId}/roles`, { method: 'PATCH', body: JSON.stringify(body) }),
  adminResetPassword: (userId, newPassword) => request(`/auth/users/${userId}/reset-password`, { method: 'POST', body: JSON.stringify({ new_password: newPassword }) }),
  changePassword: (body) => request('/auth/change-password', { method: 'POST', body: JSON.stringify(body) }),
  createUser: (body) => request('/create_user', { method: 'POST', body: JSON.stringify(body) }),
  grantAccess: (body) => request('/grant_access', { method: 'POST', body: JSON.stringify(body) }),
}
