import { useState, useEffect, useRef } from 'react'
import { useParams, useNavigate, useSearchParams } from 'react-router-dom'
import { aiWorklogAPI } from '../../api/worklogs'
import { paymentsAPI } from '../../api/payments'
import { contractsAPI } from '../../api/bids'
import { formatCurrency } from '../../utils/formatCurrency'
import {
  SparklesIcon,
  CheckCircleIcon,
  ArrowDownTrayIcon,
  DocumentTextIcon,
  ArrowLeftIcon,
  BriefcaseIcon,
  ExclamationCircleIcon,
  ExclamationTriangleIcon,
  ArrowPathIcon,
  LockClosedIcon,
  CheckIcon,
  TrashIcon,
  PlusIcon,
  PencilSquareIcon,
  ClockIcon,
} from '@heroicons/react/24/outline'
import { useAuth } from '../../context/AuthContext'
import { useToast } from '../../context/ModalToastContext'
import { getWebSocketUrl } from '../../utils/websocket'
import { WorkPageSkeleton } from '../../components/common/Skeleton'

// ─── Milestone status badge helper ───────────────────────────────────────────
const statusBadge = (status) => {
  switch (status) {
    case 'APPROVED':
    case 'PAID':
      return { label: 'Released', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' }
    case 'SUBMITTED':
      return { label: 'Under Review', cls: 'bg-amber-50 text-amber-700 border-amber-200' }
    case 'IN_PROGRESS':
      return { label: 'In Progress', cls: 'bg-blue-50 text-blue-700 border-blue-200' }
    case 'OVERDUE':
      return { label: 'Overdue', cls: 'bg-rose-50 text-rose-700 border-rose-200' }
    case 'REFUNDED':
      return { label: 'Refunded', cls: 'bg-slate-100 text-slate-600 border-slate-200' }
    default:
      return { label: 'Awaiting Escrow', cls: 'bg-gray-100 text-gray-600 border-gray-200' }
  }
}

const isApproved = (m) => m?.status === 'APPROVED' || m?.status === 'PAID'
const isFunded = (m) => m?.status === 'IN_PROGRESS' || m?.status === 'OVERDUE'
const isSubmitted = (m) => m?.status === 'SUBMITTED'
const isPending = (m) => !isApproved(m) && !isFunded(m) && !isSubmitted(m)

const extractPdfLink = (m) =>
  m?.deliverable_description?.includes('| Link:')
    ? m.deliverable_description.split('| Link:')[1]?.trim()
    : null

const FreelancerWorkPage = () => {
  const { contractId } = useParams()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { user } = useAuth()
  const toast = useToast()

  const urlMilestoneId = searchParams.get('milestone')

  useEffect(() => {
    if (user?.role === 'CLIENT' && contractId) {
      navigate(`/client/contracts/${contractId}`, { replace: true })
    }
  }, [user, contractId, navigate])

  // ── State ──────────────────────────────────────────────────────────────────
  const [loading, setLoading] = useState(true)
  const [generating, setGenerating] = useState(false)
  const [approving, setApproving] = useState(false)
  const [contextData, setContextData] = useState(null)
  const [milestonesList, setMilestonesList] = useState([])
  const [sidebarFilter, setSidebarFilter] = useState('ALL')
  const [activeMilestoneId, setActiveMilestoneId] = useState(
    urlMilestoneId ? parseInt(urlMilestoneId, 10) : null
  )

  // Per-milestone isolated workspace state:
  // { [milestoneId]: { activeDraft, notes, pdfUrl, workerError } }
  const [workspaceMap, setWorkspaceMap] = useState({})
  const [errorMsg, setErrorMsg] = useState('')
  const pollTimerRef = useRef(null)
  const activeMilestoneIdRef = useRef(activeMilestoneId)

  useEffect(() => {
    activeMilestoneIdRef.current = activeMilestoneId
  }, [activeMilestoneId])

  useEffect(() => {
    if (contractId) loadContextBundle()
    return () => {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current)
    }
  }, [contractId])

  useEffect(() => {
    if (activeMilestoneId) {
      setSearchParams({ milestone: activeMilestoneId }, { replace: true })
    }
  }, [activeMilestoneId])

  const loadContextBundle = async () => {
    setLoading(true)
    setErrorMsg('')
    try {
      const [res, milestonesRes, contractRes] = await Promise.allSettled([
        aiWorklogAPI.getContext(contractId),
        paymentsAPI.getMilestones(contractId),
        contractsAPI.getContractDetail(contractId),
      ])

      let data = {}
      if (res.status === 'fulfilled' && res.value?.data) {
        data = res.value.data
      }

      if (!data.contract && contractRes.status === 'fulfilled' && contractRes.value?.data) {
        const c = contractRes.value.data
        data.contract = {
          id: c.id,
          title: c.project?.title || c.title || `Contract #${contractId}`,
          description: c.project?.description || c.description || '',
          client_name: c.client?.first_name
            ? `${c.client.first_name} ${c.client.last_name || ''}`.trim()
            : c.client?.email || 'Client',
          rate: c.agreed_amount || c.total_amount || 0,
          status: c.status || 'ACTIVE',
        }
      }
      if (!data.contract) {
        data.contract = {
          id: contractId,
          title: `Contract #${contractId}`,
          description: '',
          client_name: 'Client',
          rate: 0,
          status: 'ACTIVE',
        }
      }

      setContextData(data)

      let milestones = []
      if (milestonesRes.status === 'fulfilled' && Array.isArray(milestonesRes.value.data)) {
        milestones = milestonesRes.value.data
      } else if (data.milestones) {
        milestones = data.milestones
      }
      setMilestonesList(milestones)

      let targetId = urlMilestoneId ? parseInt(urlMilestoneId, 10) : null
      if (!targetId || !milestones.some((m) => m.id === targetId)) {
        const revisionMilestone = milestones.find((m) => isFunded(m) && m.client_feedback?.trim())
        const firstActive =
          revisionMilestone ||
          milestones.find((m) => isFunded(m)) ||
          milestones.find((m) => isSubmitted(m)) ||
          milestones[0]
        targetId = firstActive?.id || null
      }
      setActiveMilestoneId(targetId)

      const milestoneDrafts = Array.isArray(data.milestone_drafts) ? data.milestone_drafts : []

      setWorkspaceMap((prev) => {
        const nextMap = {}
        milestones.forEach((m) => {
          const existingWS = prev[m.id] || {}
          const serverDraft =
            milestoneDrafts.find((d) => d.milestone_id === m.id) ||
            (m.id === targetId ? data.active_draft : null)
          const keepUnsavedEdits =
            serverDraft &&
            existingWS.activeDraft?.id === serverDraft.id &&
            serverDraft.status === 'DRAFT' &&
            existingWS.activeDraft?.status === 'DRAFT'
          const resolvedDraft = keepUnsavedEdits ? existingWS.activeDraft : (serverDraft || null)
          const pdfUrl = extractPdfLink(m) || resolvedDraft?.pdf_url || null

          nextMap[m.id] = {
            activeDraft: resolvedDraft,
            notes: existingWS.notes || '',
            pdfUrl,
            workerError: resolvedDraft?.last_error || existingWS.workerError || '',
          }
        })
        return nextMap
      })
    } catch (err) {
      console.error('Error loading AI context bundle:', err)
      setErrorMsg('Failed to load contract workspace. Please make sure you have access.')
    } finally {
      setLoading(false)
    }
  }

  // ── Active Milestone Workspace Helpers ─────────────────────────────────────
  const activeMilestone = milestonesList.find((m) => m.id === activeMilestoneId) || null
  const ws = activeMilestoneId ? workspaceMap[activeMilestoneId] || {} : {}
  const activeDraft = ws.activeDraft || null
  const notes = ws.notes || ''
  const workerError = ws.workerError || ''
  const pdfUrl = ws.pdfUrl || extractPdfLink(activeMilestone) || activeDraft?.pdf_url || null

  const isCompiling = Boolean(approving || activeDraft?.status === 'COMPILING')
  const hasApprovedReport = Boolean(
    pdfUrl ||
      activeDraft?.status === 'APPROVED' ||
      isSubmitted(activeMilestone) ||
      isApproved(activeMilestone)
  )

  const updateWS = (milestoneId, patch) => {
    if (!milestoneId) return
    setWorkspaceMap((prev) => ({
      ...prev,
      [milestoneId]: { ...(prev[milestoneId] || {}), ...patch },
    }))
  }

  // ── WebSocket for Async Worker Updates ─────────────────────────────────────
  useEffect(() => {
    if (!contractId) return
    const token = localStorage.getItem('access_token') || sessionStorage.getItem('access_token') || ''
    const wsUrl = getWebSocketUrl(`/ws/contract/${contractId}/`, token ? { token } : {})
    const socket = new WebSocket(wsUrl)

    socket.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        if (data.type === 'ai_draft_pdf_ready') {
          const { pdf_url, milestone_id } = data.payload || {}
          const targetMid = milestone_id || activeMilestoneIdRef.current
          if (pollTimerRef.current) {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
          }
          setApproving(false)
          if (pdf_url && targetMid) {
            setWorkspaceMap((prev) => ({
              ...prev,
              [targetMid]: {
                ...(prev[targetMid] || {}),
                pdfUrl: pdf_url,
                workerError: '',
                activeDraft: {
                  ...(prev[targetMid]?.activeDraft || {}),
                  status: 'APPROVED',
                  pdf_url,
                },
              },
            }))
          }
          toast.success('Milestone worklog PDF compiled and sent to client.')
          loadContextBundle()
        } else if (data.type === 'ai_draft_pdf_error') {
          const { error, milestone_id } = data.payload || {}
          const targetMid = milestone_id || activeMilestoneIdRef.current
          if (pollTimerRef.current) {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
          }
          setApproving(false)
          const msg = error || 'Background worker failed to compile and upload the PDF.'
          if (targetMid) {
            setWorkspaceMap((prev) => ({
              ...prev,
              [targetMid]: {
                ...(prev[targetMid] || {}),
                workerError: msg,
                activeDraft: prev[targetMid]?.activeDraft
                  ? { ...prev[targetMid].activeDraft, status: 'DRAFT', last_error: msg }
                  : null,
              },
            }))
          }
          toast.error(msg)
        } else if (
          ['milestone_submitted', 'milestone_approved', 'milestone_funded', 'milestone_rejected'].includes(
            data.type
          )
        ) {
          loadContextBundle()
        }
      } catch {
        // Ignore malformed non-JSON frames
      }
    }

    socket.onerror = () => socket.close()
    return () => socket.close()
  }, [contractId])

  // ── 1-Click Sync Form Generation ───────────────────────────────────────────
  const handleGenerateForm = async (forceRegenerate = false) => {
    if (!activeMilestoneId || generating || isCompiling) return
    setGenerating(true)
    updateWS(activeMilestoneId, { workerError: '' })

    try {
      const res = await aiWorklogAPI.generateDraft(
        contractId,
        activeMilestoneId,
        notes.trim(),
        forceRegenerate
      )
      const data = res.data || {}
      if (data.draft) {
        updateWS(activeMilestoneId, {
          activeDraft: {
            ...data.draft,
            id: data.draft_id,
            milestone_id: data.milestone_id || activeMilestoneId,
            status: 'DRAFT',
          },
          workerError: '',
        })
        toast.success(
          data.cached
            ? 'Loaded existing milestone draft form.'
            : 'Worklog form generated! Review and edit before submitting.'
        )
      }
    } catch (err) {
      const msg =
        err.response?.data?.error ||
        err.message ||
        'AI worklog generation failed. Check backend services.'
      updateWS(activeMilestoneId, { workerError: msg })
      toast.error(msg)
    } finally {
      setGenerating(false)
    }
  }

  // ── Inline Form Field Editors ──────────────────────────────────────────────
  const handleDraftPatch = (patch) => {
    if (!activeMilestoneId || !activeDraft) return
    updateWS(activeMilestoneId, {
      activeDraft: { ...activeDraft, ...patch },
    })
  }

  const handleDeliverableItemChange = (itemIdx, field, value) => {
    if (!activeDraft) return
    const deliverables = [...(activeDraft.section_deliverables || [])]
    if (deliverables[itemIdx]) {
      deliverables[itemIdx] = { ...deliverables[itemIdx], [field]: value }
      handleDraftPatch({ section_deliverables: deliverables })
    }
  }

  const handleAddDeliverableItem = () => {
    if (!activeDraft) return
    const deliverables = [...(activeDraft.section_deliverables || [])]
    deliverables.push({
      title: 'New Deliverable Item',
      description: 'Describe deliverable details and verification...',
      status: 'COMPLETED',
    })
    handleDraftPatch({ section_deliverables: deliverables })
  }

  const handleRemoveDeliverableItem = (itemIdx) => {
    if (!activeDraft) return
    const deliverables = (activeDraft.section_deliverables || []).filter((_, i) => i !== itemIdx)
    handleDraftPatch({ section_deliverables: deliverables })
  }

  // ── Async Approve & Submit via Redis/Celery Worker ─────────────────────────
  const handleApproveDraft = async () => {
    if (!activeDraft || !activeMilestoneId || isCompiling) return
    setApproving(true)
    updateWS(activeMilestoneId, {
      workerError: '',
      activeDraft: { ...activeDraft, status: 'COMPILING' },
    })

    try {
      await aiWorklogAPI.approveDraft(contractId, activeDraft.id, activeMilestoneId, activeDraft)

      // Poll fallback alongside WebSocket updates in case a WS message is missed
      let attempts = 0
      if (pollTimerRef.current) clearInterval(pollTimerRef.current)
      pollTimerRef.current = setInterval(async () => {
        attempts += 1
        try {
          const fresh = await aiWorklogAPI.getContext(contractId)
          const freshMilestones = fresh?.data?.milestones || []
          const freshM = freshMilestones.find((m) => m.id === activeMilestoneId)
          const freshDrafts = fresh?.data?.milestone_drafts || []
          const freshD = freshDrafts.find((d) => d.milestone_id === activeMilestoneId)

          if (freshD?.status === 'APPROVED' || freshM?.status === 'SUBMITTED') {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
            setApproving(false)
            loadContextBundle()
          } else if (freshD?.status === 'DRAFT' && freshD?.last_error) {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
            setApproving(false)
            updateWS(activeMilestoneId, {
              activeDraft: freshD,
              workerError: freshD.last_error,
            })
            toast.error(freshD.last_error)
          } else if (attempts >= 15) {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
            setApproving(false)
          }
        } catch {
          if (attempts >= 15) {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
            setApproving(false)
          }
        }
      }, 2000)
    } catch (err) {
      const msg = err.response?.data?.error || err.message || 'Failed to enqueue PDF compilation.'
      updateWS(activeMilestoneId, {
        workerError: msg,
        activeDraft: { ...activeDraft, status: 'DRAFT' },
      })
      toast.error(msg)
      setApproving(false)
    }
  }

  if (loading) {
    return (
      <div className="p-6">
        <WorkPageSkeleton />
      </div>
    )
  }

  if (errorMsg) {
    return (
      <div className="min-h-screen bg-gray-50 flex items-center justify-center p-4">
        <div className="max-w-md w-full bg-white border border-gray-200 rounded-3xl p-8 text-center shadow-lg">
          <ExclamationCircleIcon className="w-12 h-12 text-rose-500 mx-auto mb-3" />
          <h2 className="text-xl font-bold text-gray-900">Access Denied or Not Found</h2>
          <p className="text-gray-500 text-sm mt-2">{errorMsg}</p>
          <button
            onClick={() => navigate(`/freelancer/contracts/${contractId}`)}
            className="mt-6 px-5 py-2.5 bg-blue-600 hover:bg-blue-700 text-white text-sm font-bold rounded-xl transition-all shadow-md shadow-blue-600/20 cursor-pointer"
          >
            Back to Contract
          </button>
        </div>
      </div>
    )
  }

  const contract = contextData?.contract || {}
  const previousReports = contextData?.previous_reports || []

  return (
    <div className="flex-1 min-h-0 flex flex-col w-full h-full bg-white text-gray-900 overflow-hidden">
      {/* ── Top Header Bar ── */}
      <header className="h-14 bg-white border-b border-gray-200 flex items-center justify-between px-4 sm:px-6 shrink-0 z-20 shadow-2xs">
        <div className="flex items-center gap-3">
          <button
            onClick={() => navigate(`/freelancer/contracts/${contractId}`)}
            className="p-2 rounded-xl bg-gray-100 hover:bg-gray-200 text-gray-700 transition-colors flex items-center gap-1.5 text-xs font-bold cursor-pointer"
          >
            <ArrowLeftIcon className="w-4 h-4" />
            <span className="hidden sm:inline">Back to Contract</span>
          </button>
          <div className="h-5 w-px bg-gray-200" />
          <div>
            <h1 className="text-sm font-bold text-gray-900 flex items-center gap-2">
              <span className="line-clamp-1">{contract?.title || `Contract #${contractId}`}</span>
              <span className="hidden md:inline text-xs px-2.5 py-0.5 rounded-md bg-blue-50 text-blue-700 font-bold border border-blue-200">
                Milestone Worklog Workspace
              </span>
            </h1>
          </div>
        </div>

        {activeMilestone && (
          <div className="flex items-center gap-2">
            <span className="text-xs text-gray-400 font-medium hidden sm:inline">Target Milestone:</span>
            <select
              value={activeMilestone.id}
              onChange={(e) => setActiveMilestoneId(parseInt(e.target.value, 10))}
              className="text-xs font-bold text-gray-900 bg-gray-50 hover:bg-white border border-gray-200 rounded-lg px-2.5 py-1.5 max-w-[220px] focus:outline-none focus:border-blue-500 cursor-pointer"
            >
              {milestonesList.map((m, idx) => (
                <option key={m.id} value={m.id} disabled={isPending(m)}>
                  M{m.order || idx + 1}: {m.title} ({statusBadge(m.status).label})
                </option>
              ))}
            </select>
            <span className={`px-2.5 py-1 text-xs font-bold rounded-lg border hidden sm:inline-flex ${statusBadge(activeMilestone.status).cls}`}>
              {activeMilestone.client_feedback?.trim() && isFunded(activeMilestone)
                ? 'Revision Needed'
                : statusBadge(activeMilestone.status).label}
            </span>
          </div>
        )}
      </header>

      {/* ── Main Body: Left Form Workspace + Right Milestone History Sidebar ── */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* ══════════════════════════════════════════════════════════════
            CENTER / LEFT: Milestone 1-Click Form Workspace
        ══════════════════════════════════════════════════════════════ */}
        <div className="flex-1 min-h-0 flex flex-col min-w-0 bg-gray-50/40 overflow-y-auto">
          {!activeMilestone ? (
            <div className="flex-1 flex items-center justify-center text-center p-10">
              <div className="max-w-sm space-y-3">
                <BriefcaseIcon className="w-12 h-12 text-gray-400 mx-auto" />
                <h3 className="text-base font-bold text-gray-800">No Milestones Found</h3>
                <p className="text-xs text-gray-500">
                  This contract does not have active milestones configured yet.
                </p>
              </div>
            </div>
          ) : isApproved(activeMilestone) ? (
            /* ── COMPLETED / RELEASED MILESTONE ── */
            <div className="flex-1 flex flex-col items-center justify-center p-6 sm:p-10 text-center">
              <div className="max-w-md w-full bg-white rounded-3xl border border-gray-200 p-8 shadow-md space-y-5">
                <div className="w-16 h-16 bg-emerald-50 rounded-2xl flex items-center justify-center mx-auto text-emerald-600 shadow-sm border border-emerald-100">
                  <CheckCircleIcon className="w-9 h-9" />
                </div>
                <div>
                  <span className="px-3 py-1 rounded-full text-xs font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
                    Milestone Completed & Released
                  </span>
                  <h2 className="text-xl font-bold text-gray-900 mt-3">{activeMilestone.title}</h2>
                  <p className="text-xs text-gray-500 mt-1 leading-relaxed">
                    {activeMilestone.description ||
                      'All deliverables for this milestone were verified and payment was released.'}
                  </p>
                </div>

                <div className="p-4 bg-emerald-50/50 border border-emerald-200 rounded-2xl flex items-center justify-between">
                  <div className="text-left">
                    <p className="text-[11px] font-bold text-emerald-800 uppercase tracking-wider">
                      Payment Released
                    </p>
                    <p className="text-xs text-emerald-600">Deposited to your balance</p>
                  </div>
                  <p className="text-2xl font-black text-emerald-700">
                    {formatCurrency(activeMilestone.amount || 0)}
                  </p>
                </div>

                {pdfUrl ? (
                  <a
                    href={pdfUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="w-full flex items-center justify-center gap-2 py-3.5 px-5 bg-blue-600 hover:bg-blue-700 text-white rounded-xl text-sm font-bold shadow-md shadow-blue-600/20 transition-all cursor-pointer active:scale-98"
                  >
                    <ArrowDownTrayIcon className="w-5 h-5" />
                    Download Approved Worklog PDF
                  </a>
                ) : (
                  <div className="p-3.5 bg-gray-50 rounded-xl border border-gray-200 text-xs text-gray-500">
                    Milestone approved and payment released by client.
                  </div>
                )}

                <div className="pt-2 border-t border-gray-100 text-xs text-gray-400">
                  Select the next funded milestone from the right sidebar to continue.
                </div>
              </div>
            </div>
          ) : isPending(activeMilestone) ? (
            /* ── PENDING MILESTONE: Awaiting Escrow Deposit ── */
            <div className="flex-1 flex flex-col items-center justify-center p-6 sm:p-10 text-center">
              <div className="max-w-md w-full bg-white rounded-3xl border border-gray-200 p-8 shadow-md space-y-4">
                <div className="w-14 h-14 bg-gray-100 rounded-2xl flex items-center justify-center mx-auto text-gray-400">
                  <LockClosedIcon className="w-7 h-7" />
                </div>
                <div>
                  <span className="px-3 py-1 rounded-full text-xs font-bold bg-gray-100 text-gray-600 border border-gray-200">
                    Awaiting Client Escrow Deposit
                  </span>
                  <h2 className="text-xl font-bold text-gray-900 mt-3">{activeMilestone.title}</h2>
                  <p className="text-xs text-gray-500 mt-1 leading-relaxed">
                    This milestone has not been funded into escrow yet. Once your client deposits funds, you can generate and submit your worklog report here.
                  </p>
                </div>
                <div className="p-4 bg-gray-50 border border-gray-200 rounded-2xl flex justify-between items-center">
                  <span className="text-xs font-bold text-gray-500">Milestone Amount:</span>
                  <span className="text-xl font-black text-gray-900">
                    {formatCurrency(activeMilestone.amount || 0)}
                  </span>
                </div>
              </div>
            </div>
          ) : isSubmitted(activeMilestone) ? (
            /* ── SUBMITTED / UNDER REVIEW MILESTONE ── */
            <div className="max-w-3xl w-full mx-auto p-6 sm:p-8 space-y-5">
              <div className="bg-white rounded-3xl border border-amber-200 p-6 sm:p-8 shadow-sm space-y-5">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-gray-100 pb-4">
                  <div className="flex items-center gap-3">
                    <div className="w-11 h-11 rounded-2xl bg-amber-50 border border-amber-200 flex items-center justify-center text-amber-600 shrink-0">
                      <ClockIcon className="w-6 h-6" />
                    </div>
                    <div>
                      <span className="text-[10px] font-bold uppercase tracking-wider text-amber-700 bg-amber-50 border border-amber-200 px-2.5 py-0.5 rounded-full">
                        Submitted • Under Client Review
                      </span>
                      <h2 className="text-lg font-bold text-gray-900 mt-1">{activeMilestone.title}</h2>
                    </div>
                  </div>

                  {pdfUrl && (
                    <a
                      href={pdfUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold shadow-md shadow-blue-600/20 transition-all shrink-0 cursor-pointer"
                    >
                      <ArrowDownTrayIcon className="w-4 h-4" />
                      Download Submitted PDF
                    </a>
                  )}
                </div>

                {activeDraft ? (
                  <div className="space-y-4">
                    <div>
                      <p className="text-xs font-bold text-gray-500 uppercase tracking-wider mb-1">
                        1. Executive Summary
                      </p>
                      <p className="text-xs text-gray-700 bg-gray-50 p-3.5 rounded-xl border border-gray-200 leading-relaxed">
                        {activeDraft.section_summary}
                      </p>
                    </div>
                    {activeDraft.section_deliverables?.length > 0 && (
                      <div className="space-y-2">
                        <p className="text-xs font-bold text-gray-500 uppercase tracking-wider">
                          2. Deliverables Submitted
                        </p>
                        {activeDraft.section_deliverables.map((item, idx) => (
                          <div
                            key={idx}
                            className="p-3 rounded-xl bg-gray-50 border border-gray-200 text-xs space-y-1"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-semibold text-gray-900">{item.title}</span>
                              <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200">
                                {item.status || 'COMPLETED'}
                              </span>
                            </div>
                            {item.description && <p className="text-[11px] text-gray-600">{item.description}</p>}
                          </div>
                        ))}
                      </div>
                    )}
                    <div>
                      <p className="text-xs font-bold text-gray-500 uppercase tracking-wider mb-1">
                        3. Next Steps & Priorities
                      </p>
                      <p className="text-xs text-gray-700 bg-gray-50 p-3.5 rounded-xl border border-gray-200 leading-relaxed">
                        {activeDraft.section_next_steps}
                      </p>
                    </div>
                  </div>
                ) : (
                  <p className="text-xs text-gray-600">
                    Your milestone report PDF has been uploaded and emailed to the client for review.
                  </p>
                )}
              </div>
            </div>
          ) : (
            /* ── ACTIVE IN_PROGRESS MILESTONE: 1-Click Form Generator + Inline Editable Draft ── */
            <div className="max-w-3xl w-full mx-auto p-6 sm:p-8 space-y-5">
              {/* Revision Alert if Client Previously Requested Changes */}
              {activeMilestone.client_feedback && (
                <div className="rounded-2xl bg-amber-50 border border-amber-200 p-4 flex items-start gap-3 shadow-2xs">
                  <ExclamationTriangleIcon className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
                  <div className="text-xs">
                    <p className="font-bold text-amber-900">Client Requested Revisions</p>
                    <p className="text-amber-800 mt-1 leading-relaxed">{activeMilestone.client_feedback}</p>
                  </div>
                </div>
              )}

              {/* Fail-Fast Error Alert */}
              {workerError && (
                <div className="rounded-2xl bg-rose-50 border border-rose-200 p-4 flex items-start gap-3 shadow-2xs">
                  <ExclamationCircleIcon className="w-5 h-5 text-rose-600 shrink-0 mt-0.5" />
                  <div className="text-xs flex-1">
                    <p className="font-bold text-rose-900">Action Failed</p>
                    <p className="text-rose-800 mt-1 leading-relaxed">{workerError}</p>
                  </div>
                </div>
              )}

              {!activeDraft ? (
                /* ── Step 1: 1-Click Worklog Form Generator Card ── */
                <div className="bg-white rounded-3xl border border-gray-200 p-6 sm:p-8 shadow-sm space-y-6">
                  <div className="flex items-start justify-between gap-4 border-b border-gray-100 pb-5">
                    <div className="flex items-start gap-3.5">
                      <div className="w-11 h-11 rounded-2xl bg-blue-600 text-white flex items-center justify-center shrink-0 shadow-sm shadow-blue-600/20">
                        <SparklesIcon className="w-5 h-5" />
                      </div>
                      <div>
                        <span className="text-[10px] font-bold uppercase tracking-wider text-blue-700 bg-blue-50 border border-blue-200 px-2.5 py-0.5 rounded-full">
                          Milestone {activeMilestone.order || ''} • Active Workspace
                        </span>
                        <h2 className="text-lg font-bold text-gray-900 mt-1.5">{activeMilestone.title}</h2>
                        {activeMilestone.description && (
                          <p className="text-xs text-gray-500 mt-1 leading-relaxed">
                            {activeMilestone.description}
                          </p>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="space-y-2">
                    <label className="block text-xs font-bold text-gray-700">
                      Key Highlights or Extra Notes <span className="text-gray-400 font-normal">(optional)</span>
                    </label>
                    <textarea
                      rows={3}
                      value={notes}
                      onChange={(e) => updateWS(activeMilestoneId, { notes: e.target.value })}
                      disabled={generating}
                      placeholder="Add specific commits, endpoints, fixes, or verification steps to highlight in the generated form..."
                      className="w-full text-xs text-gray-900 bg-gray-50 hover:bg-white focus:bg-white p-3.5 rounded-2xl border border-gray-200 focus:border-blue-500 focus:ring-2 focus:ring-blue-500/15 transition-colors leading-relaxed"
                    />
                    <p className="text-[11px] text-gray-400">
                      Context is automatically grounded in your project scope, prior completed milestone summaries, and active requirements.
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => handleGenerateForm(false)}
                    disabled={generating}
                    className="w-full flex items-center justify-center gap-2.5 py-3.5 px-6 rounded-2xl bg-blue-600 hover:bg-blue-700 disabled:opacity-60 text-white text-sm font-bold shadow-md shadow-blue-600/20 transition-all cursor-pointer active:scale-98"
                  >
                    {generating ? (
                      <>
                        <ArrowPathIcon className="w-5 h-5 animate-spin" />
                        Fetching Project & Previous Milestone Context...
                      </>
                    ) : (
                      <>
                        <SparklesIcon className="w-5 h-5" />
                        {activeMilestone.client_feedback
                          ? 'Generate Revised Worklog Form'
                          : 'Generate Milestone Worklog Form'}
                      </>
                    )}
                  </button>
                </div>
              ) : (
                /* ── Step 2: Inline Editable Draft Form Card ── */
                <div className="rounded-3xl bg-white border border-blue-200 p-6 sm:p-7 shadow-md space-y-5">
                  {/* Form Header */}
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between pb-4 border-b border-gray-100 gap-3">
                    <div className="flex items-center gap-2.5 flex-1">
                      <DocumentTextIcon className="w-5 h-5 text-blue-600 shrink-0" />
                      {!isCompiling && !hasApprovedReport ? (
                        <input
                          type="text"
                          value={activeDraft.title || ''}
                          onChange={(e) => handleDraftPatch({ title: e.target.value })}
                          className="font-bold text-gray-900 text-sm w-full bg-gray-50 hover:bg-white focus:bg-white border border-transparent hover:border-gray-200 focus:border-blue-500 rounded-lg px-2.5 py-1.5 transition-colors"
                          placeholder="Milestone Report Title..."
                        />
                      ) : (
                        <h4 className="text-sm font-bold text-gray-900">{activeDraft.title}</h4>
                      )}
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      {!isCompiling && (
                        <button
                          type="button"
                          onClick={() => handleGenerateForm(true)}
                          disabled={generating}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-100 hover:bg-gray-200 text-gray-700 text-xs font-bold transition-colors cursor-pointer disabled:opacity-50"
                        >
                          <ArrowPathIcon className={`w-3.5 h-3.5 ${generating ? 'animate-spin' : ''}`} />
                          {generating ? 'Regenerating...' : 'Regenerate'}
                        </button>
                      )}
                      <span className="px-2.5 py-1 rounded-lg bg-blue-50 text-blue-700 border border-blue-200 text-xs font-bold">
                        {activeMilestone.title}
                      </span>
                    </div>
                  </div>

                  {/* Editing Guidance Pill */}
                  {!isCompiling && (
                    <div className="flex items-center justify-between text-[11px] text-blue-700 bg-blue-50/70 border border-blue-200 rounded-xl px-3.5 py-2">
                      <span className="font-semibold flex items-center gap-1.5">
                        <PencilSquareIcon className="w-3.5 h-3.5 text-blue-600" />
                        Editable Milestone Form — Review, customize, add or remove deliverables before compiling PDF
                      </span>
                    </div>
                  )}

                  {/* Section 1: Executive Summary */}
                  <div className="space-y-1.5">
                    <p className="text-xs font-bold text-blue-600 uppercase tracking-wider">
                      1. Milestone Progress Summary
                    </p>
                    <textarea
                      rows={4}
                      disabled={isCompiling}
                      value={activeDraft.section_summary || ''}
                      onChange={(e) => handleDraftPatch({ section_summary: e.target.value })}
                      placeholder="Summarize the core milestone work completed..."
                      className="w-full text-xs text-gray-800 bg-gray-50 hover:bg-white focus:bg-white p-3.5 rounded-xl border border-gray-200 focus:border-blue-500 focus:ring-2 focus:ring-blue-500/10 leading-relaxed transition-colors"
                    />
                  </div>

                  {/* Section 2: Deliverables Completed */}
                  <div className="space-y-2.5">
                    <div className="flex items-center justify-between">
                      <p className="text-xs font-bold text-blue-600 uppercase tracking-wider">
                        2. Deliverables & Tasks Completed
                      </p>
                      {!isCompiling && (
                        <button
                          type="button"
                          onClick={handleAddDeliverableItem}
                          className="inline-flex items-center gap-1 text-[11px] font-bold text-blue-600 hover:text-blue-700 hover:underline cursor-pointer"
                        >
                          <PlusIcon className="w-3.5 h-3.5" /> Add Deliverable
                        </button>
                      )}
                    </div>

                    <div className="space-y-2.5">
                      {(activeDraft.section_deliverables || []).map((item, idx) => (
                        <div
                          key={idx}
                          className="p-3.5 rounded-2xl bg-gray-50 border border-gray-200 text-xs space-y-2"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <input
                              type="text"
                              disabled={isCompiling}
                              value={item.title || ''}
                              onChange={(e) => handleDeliverableItemChange(idx, 'title', e.target.value)}
                              placeholder="Deliverable Title..."
                              className="font-bold text-gray-900 bg-white border border-gray-200 rounded-lg px-2.5 py-1.5 text-xs flex-1 focus:border-blue-500 focus:outline-none"
                            />
                            <div className="flex items-center gap-1.5 shrink-0">
                              <select
                                disabled={isCompiling}
                                value={item.status || 'COMPLETED'}
                                onChange={(e) => handleDeliverableItemChange(idx, 'status', e.target.value)}
                                className="text-[10px] font-bold px-2 py-1.5 rounded-lg bg-white text-blue-700 border border-gray-200 focus:outline-none"
                              >
                                <option value="COMPLETED">COMPLETED</option>
                                <option value="IN_PROGRESS">IN PROGRESS</option>
                                <option value="VERIFIED">VERIFIED</option>
                              </select>
                              {!isCompiling && (
                                <button
                                  type="button"
                                  onClick={() => handleRemoveDeliverableItem(idx)}
                                  title="Delete Item"
                                  className="p-1 text-gray-400 hover:text-rose-600 transition-colors cursor-pointer"
                                >
                                  <TrashIcon className="w-4 h-4" />
                                </button>
                              )}
                            </div>
                          </div>

                          <textarea
                            rows={2}
                            disabled={isCompiling}
                            value={item.description || ''}
                            onChange={(e) => handleDeliverableItemChange(idx, 'description', e.target.value)}
                            placeholder="Deliverable implementation details & verification notes..."
                            className="w-full text-[11px] text-gray-700 bg-white p-2.5 rounded-lg border border-gray-200 focus:border-blue-500 focus:outline-none"
                          />
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Section 3: Next Steps */}
                  <div className="space-y-1.5">
                    <p className="text-xs font-bold text-blue-600 uppercase tracking-wider">
                      3. Next Steps & Priorities
                    </p>
                    <textarea
                      rows={3}
                      disabled={isCompiling}
                      value={activeDraft.section_next_steps || ''}
                      onChange={(e) => handleDraftPatch({ section_next_steps: e.target.value })}
                      placeholder="Upcoming milestone goals or final handover notes..."
                      className="w-full text-xs text-gray-800 bg-gray-50 hover:bg-white focus:bg-white p-3.5 rounded-xl border border-gray-200 focus:border-blue-500 focus:ring-2 focus:ring-blue-500/10 leading-relaxed transition-colors"
                    />
                  </div>

                  {/* Async Approve & Submit Footer Button */}
                  <div className="pt-2">
                    <button
                      type="button"
                      onClick={handleApproveDraft}
                      disabled={isCompiling || generating}
                      className="w-full flex items-center justify-center gap-2 py-3.5 px-6 rounded-2xl bg-blue-600 hover:bg-blue-700 text-white text-xs sm:text-sm font-bold shadow-md shadow-blue-600/20 transition-all disabled:opacity-60 active:scale-98 cursor-pointer"
                    >
                      {isCompiling ? (
                        <>
                          <ArrowPathIcon className="w-5 h-5 animate-spin" />
                          Worker Compiling PDF, Uploading to Azure & Emailing Client...
                        </>
                      ) : (
                        <>
                          <CheckCircleIcon className="w-5 h-5" />
                          Approve & Submit Official PDF to Client
                        </>
                      )}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* ══════════════════════════════════════════════════════════════
            RIGHT SIDEBAR: Milestone History & Previous Project Reports
        ══════════════════════════════════════════════════════════════ */}
        <aside className="w-72 lg:w-80 bg-white text-gray-900 flex flex-col shrink-0 overflow-hidden border-l border-gray-200 shadow-xs">
          {/* Header */}
          <div className="p-4 border-b border-gray-100 bg-gray-50/60 space-y-3 shrink-0">
            <div className="flex items-center justify-between">
              <div>
                <p className="text-[10px] uppercase tracking-widest font-extrabold text-gray-400">
                  Milestone History
                </p>
                <p className="text-xs text-gray-900 font-bold line-clamp-1 mt-0.5">{contract?.title}</p>
              </div>
              <span className="text-[10px] px-2 py-0.5 rounded-md bg-white text-gray-700 font-bold border border-gray-200 shadow-2xs">
                {milestonesList.filter((m) => isApproved(m)).length}/{milestonesList.length}
              </span>
            </div>

            {/* Category Filter Pills for Right Sidebar */}
            <div className="grid grid-cols-4 gap-1 p-1 bg-gray-100 rounded-xl text-[10px] font-bold text-gray-600">
              {[
                { key: 'ALL', label: 'All' },
                { key: 'ACTIVE', label: 'Active' },
                { key: 'REVIEW', label: 'Review' },
                { key: 'DONE', label: 'Done' },
              ].map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  onClick={() => setSidebarFilter(tab.key)}
                  className={`py-1 rounded-lg transition-all cursor-pointer ${
                    sidebarFilter === tab.key
                      ? 'bg-white text-gray-900 shadow-2xs'
                      : 'hover:text-gray-900'
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>

          {/* Scrollable Milestone Cards & Previous Reports */}
          <div className="flex-1 min-h-0 overflow-y-auto py-3 space-y-3 px-3">
            {milestonesList.length === 0 ? (
              <p className="text-xs text-gray-400 p-4 text-center italic">
                No milestones configured for this contract.
              </p>
            ) : (
              <div className="space-y-2">
                {milestonesList
                  .filter((m) => {
                    if (sidebarFilter === 'ACTIVE') return isFunded(m)
                    if (sidebarFilter === 'REVIEW') return isSubmitted(m)
                    if (sidebarFilter === 'DONE') return isApproved(m)
                    return true
                  })
                  .map((m, idx) => {
                  const isActive = m.id === activeMilestoneId
                  const isDone = isApproved(m)
                  const isLocked = isPending(m)
                  const hasRev = isFunded(m) && Boolean(m.client_feedback?.trim())
                  const badge = statusBadge(m.status)
                  const milestoneWS = workspaceMap[m.id] || {}
                  const milestonePdf = milestoneWS.pdfUrl || extractPdfLink(m) || null
                  const stepNum = m.order || milestonesList.findIndex((x) => x.id === m.id) + 1 || idx + 1

                  return (
                    <div
                      key={m.id}
                      onClick={() => !isLocked && setActiveMilestoneId(m.id)}
                      className={`group relative rounded-2xl p-3.5 transition-all duration-200 border ${
                        isActive
                          ? 'bg-blue-50/40 border-blue-400 ring-2 ring-blue-500/15 shadow-xs'
                          : isLocked
                          ? 'bg-gray-50/80 border-gray-200 opacity-60 cursor-not-allowed'
                          : 'bg-white border-gray-200 hover:bg-gray-50 hover:border-gray-300 cursor-pointer shadow-2xs'
                      }`}
                    >
                      <div className="flex items-start gap-2.5">
                        <div
                          className={`w-6 h-6 rounded-lg flex items-center justify-center shrink-0 text-[11px] font-black mt-0.5 ${
                            isDone
                              ? 'bg-emerald-600 text-white shadow-2xs'
                              : isSubmitted(m)
                              ? 'bg-amber-500 text-white'
                              : hasRev
                              ? 'bg-rose-600 text-white'
                              : isFunded(m)
                              ? 'bg-blue-600 text-white'
                              : 'bg-gray-200 text-gray-500'
                          }`}
                        >
                          {isDone ? <CheckIcon className="w-3.5 h-3.5 stroke-[3]" /> : stepNum}
                        </div>

                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-1">
                            <p
                              className={`text-xs font-bold truncate ${
                                isActive
                                  ? 'text-blue-900 font-extrabold'
                                  : 'text-gray-900 group-hover:text-blue-600'
                              }`}
                            >
                              {m.title}
                            </p>
                            {isLocked && <LockClosedIcon className="w-3.5 h-3.5 text-gray-400 shrink-0" />}
                          </div>

                          <div className="flex items-center justify-between gap-2 mt-1.5">
                            <span
                              className={`text-[10px] font-bold px-2 py-0.5 rounded-md border ${
                                hasRev ? 'bg-rose-50 text-rose-700 border-rose-200' : badge.cls
                              }`}
                            >
                              {hasRev ? 'Revision' : badge.label}
                            </span>
                            <span className="text-[11px] font-black text-gray-900">
                              {formatCurrency(m.amount || 0)}
                            </span>
                          </div>

                          {milestonePdf && (isDone || isSubmitted(m)) && (
                            <div className="mt-2.5 pt-2 border-t border-gray-100 flex items-center justify-between">
                              <span
                                className={`text-[10px] font-bold ${
                                  isDone ? 'text-emerald-700' : 'text-amber-700'
                                }`}
                              >
                                {isDone ? 'Report Verified' : 'Report Submitted'}
                              </span>
                              <a
                                href={milestonePdf}
                                target="_blank"
                                rel="noreferrer"
                                onClick={(e) => e.stopPropagation()}
                                className={`inline-flex items-center gap-1 px-2.5 py-1 text-[10px] font-bold rounded-lg border transition-all shadow-2xs cursor-pointer ${
                                  isDone
                                    ? 'bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border-emerald-200'
                                    : 'bg-amber-50 hover:bg-amber-100 text-amber-700 border-amber-200'
                                }`}
                              >
                                <ArrowDownTrayIcon className="w-3 h-3" /> PDF
                              </a>
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

            {/* Previous Project Reports Archive */}
            {previousReports.length > 0 && (
              <div className="pt-3 border-t border-gray-100 space-y-2">
                <p className="px-1 text-[10px] uppercase tracking-widest font-extrabold text-gray-400">
                  Previous Milestone PDFs
                </p>
                {previousReports.map((rep) => (
                  <a
                    key={`${rep.type}-${rep.id}`}
                    href={rep.pdf_url}
                    target="_blank"
                    rel="noreferrer"
                    className="flex items-center justify-between gap-2 p-3 rounded-xl bg-gray-50 hover:bg-blue-50/50 border border-gray-200 hover:border-blue-200 transition-colors group"
                  >
                    <div className="min-w-0">
                      <p className="text-[11px] font-bold text-gray-800 truncate group-hover:text-blue-700">
                        {rep.title}
                      </p>
                      <p className="text-[10px] text-gray-400 mt-0.5">
                        {new Date(rep.created_at).toLocaleDateString()}
                      </p>
                    </div>
                    <ArrowDownTrayIcon className="w-4 h-4 text-gray-400 group-hover:text-blue-600 shrink-0" />
                  </a>
                ))}
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  )
}

export default FreelancerWorkPage
