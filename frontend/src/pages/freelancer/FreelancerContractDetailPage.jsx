import { useState, useEffect, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import {
  ArrowLeft, ShieldCheck, CheckCircle2, Clock, AlertTriangle,
  IndianRupee, User, MessageSquare, Upload, Download,
  ExternalLink, ChevronRight, FileText, Check, X,
  CreditCard, Sparkles, RefreshCw, AlertCircle, Calendar,
  Briefcase, Send, Lock, Unlock, Eye, Wallet, Star
} from 'lucide-react'
import { contractsAPI, reviewsAPI } from '../../api/bids'
import { paymentsAPI } from '../../api/payments'
import { deliverableAPI, uploadAPI } from '../../api/worklogs'
import { formatCurrency } from '../../utils/formatCurrency'
import { formatDate } from '../../utils/formatDate'
import { getWebSocketUrl } from '../../utils/websocket'
import { DetailPageSkeleton } from '../../components/common/Skeleton'
import { useToast, useConfirm } from '../../context/ModalToastContext'

export default function FreelancerContractDetailPage() {
  const { contractId } = useParams()
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()

  // State
  const [contract, setContract] = useState(null)
  const [milestones, setMilestones] = useState([])
  const [deliverables, setDeliverables] = useState([])
  const [loading, setLoading] = useState(true)
  const [actionLoading, setActionLoading] = useState(false)
  const [draftMilestones, setDraftMilestones] = useState([])

  // Modals
  const [showSubmitModal, setShowSubmitModal] = useState(false)
  const [selectedMilestone, setSelectedMilestone] = useState(null)
  const [showDisputeModal, setShowDisputeModal] = useState(false)

  // Client Rating & Review State
  const [existingReview, setExistingReview] = useState(null)
  const [showRatingModal, setShowRatingModal] = useState(false)
  const [selectedRating, setSelectedRating] = useState(5)
  const [hoverRating, setHoverRating] = useState(0)
  const [reviewText, setReviewText] = useState('')
  const [submittingRating, setSubmittingRating] = useState(false)

  // Submit Deliverable Form
  const [submitForm, setSubmitForm] = useState({
    deliverable_description: '',
    files_link: '',
  })
  const [uploadingFile, setUploadingFile] = useState(false)
  const [uploadProgress, setUploadProgress] = useState(0)

  const handleFileUpload = async (e) => {
    const file = e.target.files[0]
    if (!file) return
    
    setUploadingFile(true)
    setUploadProgress(0)
    try {
      const res = await uploadAPI.uploadFile(file, '', (progressEvent) => {
        const percentCompleted = Math.round((progressEvent.loaded * 100) / progressEvent.total)
        setUploadProgress(percentCompleted)
      })
      if (res.data?.url) {
        setSubmitForm((prev) => ({
          ...prev,
          files_link: res.data.url
        }))
        toast.success(`File "${file.name}" uploaded successfully!`)
      }
    } catch (err) {
      console.error('File upload error:', err)
      toast.error(err.response?.data?.error || 'Failed to upload file.')
    } finally {
      setUploadingFile(false)
      setUploadProgress(0)
    }
  }

  // Dispute form state
  const [disputeForm, setDisputeForm] = useState({
    reason: 'PAYMENT_DELAY',
    description: '',
  })

  const wsRef = useRef(null)
  const draftWsRef = useRef(null)

  // Live draft preview over WebSocket
  useEffect(() => {
    if (!contractId || milestones.length > 0) {
      if (draftWsRef.current) {
        draftWsRef.current.close()
        draftWsRef.current = null
      }
      return
    }

    const token =
      localStorage.getItem('access_token') ||
      sessionStorage.getItem('access_token') ||
      ''
    const wsUrl = getWebSocketUrl(`/ws/contract-draft/${contractId}/`, token ? { token } : {})

    const ws = new WebSocket(wsUrl)
    draftWsRef.current = ws

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        if (data.type === 'draft_update') {
          setDraftMilestones(data.payload || [])
        }
      } catch (err) {
        console.error('Error parsing draft WS message:', err)
      }
    }

    ws.onerror = () => ws.close()

    return () => {
      ws.close()
    }
  }, [contractId, milestones])

  useEffect(() => {
    loadContractData()
  }, [contractId])

  // ── Contract WebSocket — real-time milestone status updates ───────────────
  useEffect(() => {
    if (!contractId) return
    const token =
      localStorage.getItem('access_token') ||
      sessionStorage.getItem('access_token') ||
      ''
    const wsUrl = getWebSocketUrl(`/ws/contract/${contractId}/`, token ? { token } : {})

    const ws = new WebSocket(wsUrl)
    wsRef.current = ws

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        const milestoneEvents = [
          'milestone_funded', 'milestone_submitted',
          'milestone_approved', 'milestone_rejected',
          'milestone_overdue', 'milestone_refunded',
          'worklog_update',
        ]
        if (milestoneEvents.includes(data.type)) {
          loadContractData()
        }
      } catch {}
    }

    ws.onerror = () => ws.close()

    return () => {
      ws.close()
    }
  }, [contractId])

  const loadContractData = async () => {
    setLoading(true)
    try {
      const [contractRes, milestonesRes, deliverablesRes, reviewsRes] = await Promise.allSettled([
        contractsAPI.getContractDetail(contractId),
        paymentsAPI.getMilestones(contractId),
        deliverableAPI.getDeliverables(contractId),
        reviewsAPI.getContractReviews(contractId),
      ])

      let contractObj = null
      let ms = []
      if (contractRes.status === 'fulfilled') {
        contractObj = contractRes.value.data
        setContract(contractObj)
      }
      if (milestonesRes.status === 'fulfilled') {
        ms = milestonesRes.value.data?.results || milestonesRes.value.data || []
        setMilestones(ms)
      } else {
        console.error('Milestones request rejected:', milestonesRes.reason)
      }
      if (deliverablesRes.status === 'fulfilled') {
        setDeliverables(deliverablesRes.value.data?.results || deliverablesRes.value.data || [])
      }

      let freelancerReview = null
      if (reviewsRes.status === 'fulfilled') {
        const rList = reviewsRes.value.data?.results || reviewsRes.value.data || []
        freelancerReview = rList.find((r) => r.reviewer_type === 'FREELANCER') || null
        setExistingReview(freelancerReview)
      }

      const allMilestonesReleased = ms.length > 0 && ms.every((m) => m.status === 'APPROVED' || m.status === 'PAID')
      const isCompletedContract = allMilestonesReleased || (contractObj && !contractObj.is_active && contractObj.status === 'COMPLETED')
      if (isCompletedContract && !freelancerReview) {
        setShowRatingModal(true)
      }
    } catch (e) {
      console.error('Error loading contract data:', e)
    } finally {
      setLoading(false)
    }
  }

  const handleSubmitClientRating = async () => {
    if (!selectedRating || selectedRating < 1) {
      toast.warning('Please select a star rating from 1 to 5 stars.')
      return
    }
    setSubmittingRating(true)
    try {
      await reviewsAPI.createReview({
        contract_id: parseInt(contractId, 10),
        rating: selectedRating,
        review_text: reviewText.trim(),
      })
      toast.success(`Thank you! Your ${selectedRating}-star review for the client has been submitted.`, 'Rating Submitted')
      setShowRatingModal(false)
      setReviewText('')
      loadContractData()
    } catch (err) {
      console.error('Error submitting client rating:', err)
      toast.error(err.response?.data?.error || err.response?.data?.message || 'Failed to submit client rating.')
    } finally {
      setSubmittingRating(false)
    }
  }

  /* ── Calculations & Metrics ──────────────────────────────────────────────── */
  const totalBudget = parseFloat(contract?.agreed_amount || contract?.project?.budget || 0)
  
  const releasedAmount = milestones
    .filter((m) => m.status === 'APPROVED' || m.status === 'PAID')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)
  
  const inEscrowAmount = milestones
    .filter((m) => m.status === 'IN_PROGRESS' || m.status === 'OVERDUE' || m.status === 'SUBMITTED' || m.status === 'FUNDED')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)

  const pendingFundingAmount = milestones
    .filter((m) => m.status === 'PENDING')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)

  const progressPercent = totalBudget > 0 ? Math.min(100, Math.round((releasedAmount / totalBudget) * 100)) : 0

  /* ── Submit Milestone Deliverable ────────────────────────────────────────── */
  const handleSubmitDeliverable = async (e) => {
    e.preventDefault()
    if (!selectedMilestone || !submitForm.deliverable_description) return
    setActionLoading(true)

    try {
      await paymentsAPI.completeMilestone(selectedMilestone.id, {
        deliverable_description: `${submitForm.deliverable_description}${submitForm.files_link ? ` | Link: ${submitForm.files_link}` : ''}`,
      })
      setShowSubmitModal(false)
      setSubmitForm({ deliverable_description: '', files_link: '' })
      loadContractData()
    } catch (e) {
      console.error('Submit deliverable error:', e)
      setShowSubmitModal(false)
      loadContractData()
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Raise Dispute ───────────────────────────────────────────────────────── */
  const handleRaiseDispute = async (e) => {
    e.preventDefault()
    setActionLoading(true)
    try {
      await paymentsAPI.raiseDispute(contractId, disputeForm.reason, disputeForm.description)
      toast.success('Dispute submitted. Our support team has been notified.')
      setShowDisputeModal(false)
      setDisputeForm({ reason: 'PAYMENT_DELAY', description: '' })
      loadContractData()
    } catch (e) {
      console.error(e)
      toast.error(e.response?.data?.error || e.response?.data?.message || 'Failed to submit dispute.')
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Proposal Actions ────────────────────────────────────────────────────── */
  const handleAcceptProposal = async () => {
    setActionLoading(true)
    try {
      await contractsAPI.acceptProposal(contractId)
      loadContractData()
    } catch (e) {
      console.error(e)
    } finally {
      setActionLoading(false)
    }
  }

  const handleDeclineProposal = async () => {
    const ok = await confirm({
      title: 'Decline Contract Proposal',
      message: 'Are you sure you want to decline this contract proposal? This will delete the proposal and reset your bid to pending.',
      confirmText: 'Decline Proposal',
      type: 'danger',
    })
    if (!ok) return

    setActionLoading(true)
    try {
      await contractsAPI.declineProposal(contractId)
      toast.info('Contract proposal declined.')
      navigate('/freelancer/contracts')
    } catch (e) {
      console.error(e)
      toast.error('Failed to decline proposal.')
    } finally {
      setActionLoading(false)
    }
  }

  if (loading) {
    return (
      <div className="py-8 px-4 sm:px-6 lg:px-8">
        <DetailPageSkeleton />
      </div>
    )
  }

  if (!contract) {
    return (
      <div className="max-w-xl mx-auto py-16 text-center space-y-4">
        <AlertCircle className="w-12 h-12 text-red-500 mx-auto" />
        <h2 className="text-xl font-bold text-gray-900">Contract Not Found</h2>
        <p className="text-sm text-gray-500">The requested contract could not be located.</p>
        <button onClick={() => navigate('/freelancer/contracts')} className="btn-primary">
          Return to Contracts
        </button>
      </div>
    )
  }

  const project = contract.project || contract.bid?.project || {}
  const client = contract.client || contract.bid?.project?.client || {}
  const clientName = `${client.first_name || ''} ${client.last_name || ''}`.trim() || client.email?.split('@')[0] || 'Client'
  const freelancer = contract.freelancer || contract.bid?.freelancer || {}
  const freelancerName = `${freelancer.first_name || ''} ${freelancer.last_name || ''}`.trim() || 'Freelancer'
  const startDate = contract.start_date ? formatDate(contract.start_date) : '—'
  const deadline = project.deadline ? formatDate(project.deadline) : 'Flexible'

  return (
    <div className="space-y-8 max-w-7xl mx-auto pb-12">
      {/* ── Back button & Top bar ────────────────────────────────────────── */}
      <div className="flex items-center justify-between">
        <button
          onClick={() => navigate('/freelancer/contracts')}
          className="inline-flex items-center gap-2 text-sm font-bold text-gray-600 hover:text-primary-600 transition-colors cursor-pointer"
        >
          <ArrowLeft className="w-4 h-4" /> Back to My Contracts
        </button>

        <div className="flex items-center gap-2.5">
          {((milestones.length > 0 && milestones.every((m) => m.status === 'APPROVED' || m.status === 'PAID')) || (!contract.is_active && contract.status === 'COMPLETED')) && (
            existingReview ? (
              <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-50 text-amber-700 border border-amber-200 text-xs font-bold">
                <Star className="w-3.5 h-3.5 fill-amber-400 text-amber-500" />
                Client Rated {existingReview.rating}/5
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setShowRatingModal(true)}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-bold shadow-sm transition-all cursor-pointer"
              >
                <Star className="w-3.5 h-3.5 fill-white" />
                Rate Client
              </button>
            )
          )}
          {contract.is_active && contract.status === 'ACTIVE' && (
            <button
              type="button"
              onClick={() => setShowDisputeModal(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white hover:bg-amber-50 text-amber-700 border border-amber-200 text-xs font-bold transition-colors cursor-pointer"
            >
              <AlertTriangle className="w-3.5 h-3.5" /> Raise Dispute
            </button>
          )}
        </div>
      </div>

      {/* ── Proposal Acceptance Banner ──────────────────────────────────── */}
      {contract.status === 'PENDING_ACCEPTANCE' && milestones.length > 0 && (
        <div className="bg-gradient-to-r from-primary-50 to-indigo-50 border border-primary-100 rounded-3xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-6 shadow-sm">
          <div className="space-y-1">
            <h3 className="text-base font-bold text-gray-900 flex items-center gap-2">
              <Sparkles className="w-5 h-5 text-primary-600 animate-pulse" />
              Contract Proposal Received!
            </h3>
            <p className="text-xs text-gray-500 max-w-2xl">
              Please review the project details, budget, and milestone terms below. You must accept this proposal to activate the contract and begin logging work.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <button
              onClick={handleDeclineProposal}
              disabled={actionLoading}
              className="px-4 py-2 text-xs font-bold text-red-600 bg-red-50 hover:bg-red-100 border border-red-200 rounded-xl transition-all"
            >
              Decline Proposal
            </button>
            <button
              onClick={handleAcceptProposal}
              disabled={actionLoading}
              className="px-5 py-2 text-xs font-bold text-white bg-primary-600 hover:bg-primary-700 rounded-xl shadow-sm transition-all flex items-center gap-1.5"
            >
              <Check className="w-4 h-4" /> Accept Contract
            </button>
          </div>
        </div>
      )}

      {/* ── Main Contract Header Card ────────────────────────────────────── */}
      <div className="bg-white rounded-3xl p-8 border border-gray-200/80 shadow-sm space-y-6">
        <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-6 pb-6 border-b border-gray-100">
          <div className="space-y-3 flex-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className={`px-3 py-1 rounded-full text-xs font-bold flex items-center gap-1.5 ${
                contract.status === 'ACTIVE'
                  ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                  : contract.status === 'PENDING_ACCEPTANCE'
                  ? 'bg-amber-50 text-amber-700 border border-amber-200'
                  : contract.status === 'TERMINATED'
                  ? 'bg-red-50 text-red-700 border border-red-200'
                  : 'bg-blue-50 text-blue-700 border border-blue-200'
              }`}>
                <span className={`w-1.5 h-1.5 rounded-full ${
                  contract.status === 'ACTIVE' ? 'bg-emerald-500 animate-pulse' :
                  contract.status === 'PENDING_ACCEPTANCE' ? 'bg-amber-500 animate-pulse' :
                  contract.status === 'TERMINATED' ? 'bg-red-500' : 'bg-blue-500'
                }`} />
                {contract.status === 'ACTIVE' ? 'Active Contract' :
                 contract.status === 'PENDING_ACCEPTANCE' ? 'Pending Acceptance' :
                 contract.status === 'TERMINATED' ? 'Terminated' : 'Completed'}
              </span>
              <span className="text-xs font-semibold text-gray-400">Contract #{contract.id}</span>
            </div>

            <h1 className="text-2xl sm:text-3xl font-black text-gray-900 tracking-tight">
              {project.title || `Contract #${contract.id}`}
            </h1>
            <p className="text-xs text-gray-500 flex items-center gap-2">
              <Calendar className="w-3.5 h-3.5 text-gray-400" /> Started on {startDate} · Target Deadline: {deadline}
            </p>
          </div>

          {/* Client Profile Card */}
          <div className="flex items-center gap-4 bg-gray-50/80 p-4 rounded-2xl border border-gray-100 flex-shrink-0">
            <div className="flex items-center gap-3">
              {client.avatar || client.profile_photo ? (
                <img src={client.avatar || client.profile_photo} alt={clientName} className="w-10 h-10 rounded-full object-cover border border-gray-200" />
              ) : (
                <div className="w-10 h-10 rounded-full bg-primary-600 text-white font-bold text-xs flex items-center justify-center">
                  {clientName.slice(0, 2).toUpperCase()}
                </div>
              )}
              <div>
                <p className="text-xs font-bold text-gray-900">{clientName}</p>
                <p className="text-[11px] text-gray-500">{client.email}</p>
              </div>
            </div>

            <div className="h-8 w-px bg-gray-200" />

            <button
              onClick={() => navigate(`/freelancer/messages?client=${client.id}`)}
              className="p-2.5 bg-white hover:bg-primary-50 text-gray-700 hover:text-primary-600 rounded-xl border border-gray-200 transition-colors flex items-center gap-1.5 text-xs font-bold"
              title="Message Client"
            >
              <MessageSquare className="w-4 h-4 text-primary-600" />
              <span>Message</span>
            </button>
          </div>
        </div>

        {/* Contract Key Terms Grid */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          <div className="bg-primary-50/60 rounded-2xl p-4 border border-primary-100">
            <p className="text-[11px] font-bold text-primary-600 uppercase tracking-wider">Total Contract Budget</p>
            <p className="text-2xl font-black text-gray-900 mt-1">{formatCurrency(totalBudget)}</p>
          </div>

          <div className="bg-gray-50 rounded-2xl p-4 border border-gray-100">
            <p className="text-[11px] font-bold text-gray-400 uppercase tracking-wider">Contract Type</p>
            <p className="text-base font-bold text-gray-900 mt-1">Milestone-wise</p>
          </div>

          <div className="bg-emerald-50/60 rounded-2xl p-4 border border-emerald-100">
            <p className="text-[11px] font-bold text-emerald-600 uppercase tracking-wider">Earnings Released</p>
            <p className="text-xl font-black text-gray-900 mt-1">{formatCurrency(releasedAmount)}</p>
          </div>

          <div className="bg-indigo-50/60 rounded-2xl p-4 border border-indigo-100">
            <p className="text-[11px] font-bold text-indigo-600 uppercase tracking-wider">Secured in Escrow</p>
            <p className="text-xl font-black text-gray-900 mt-1">{formatCurrency(inEscrowAmount)}</p>
          </div>
        </div>

        {/* ── Payment Progress Bar ──────────────────────────────────────── */}
        <div className="bg-gray-50 rounded-2xl p-5 border border-gray-100 space-y-3">
          <div className="flex flex-wrap items-center justify-between text-xs gap-2">
            <span className="font-bold text-gray-800 flex items-center gap-1.5">
              <IndianRupee className="w-4 h-4 text-emerald-600" />
              Contract Release Progress: {formatCurrency(releasedAmount)} / {formatCurrency(totalBudget)} released
            </span>
            <span className="font-black text-primary-600">{progressPercent}% Completed</span>
          </div>

          {/* Visual Bar */}
          <div className="h-3 bg-gray-200 rounded-full overflow-hidden flex">
            <div
              className="bg-emerald-500 transition-all duration-300 rounded-l-full"
              style={{ width: `${progressPercent}%` }}
              title={`Released: ${formatCurrency(releasedAmount)}`}
            />
            <div
              className="bg-indigo-400 transition-all duration-300"
              style={{ width: `${totalBudget > 0 ? (inEscrowAmount / totalBudget) * 100 : 0}%` }}
              title={`In Escrow: ${formatCurrency(inEscrowAmount)}`}
            />
          </div>

          {/* Chips legend */}
          <div className="flex flex-wrap items-center gap-4 text-[11px] text-gray-500 pt-1">
            <span className="flex items-center gap-1.5 font-medium">
              <span className="w-2.5 h-2.5 rounded-full bg-emerald-500" /> Released ({formatCurrency(releasedAmount)})
            </span>
            <span className="flex items-center gap-1.5 font-medium">
              <span className="w-2.5 h-2.5 rounded-full bg-indigo-400" /> Funded in Escrow ({formatCurrency(inEscrowAmount)})
            </span>
            <span className="flex items-center gap-1.5 font-medium">
              <span className="w-2.5 h-2.5 rounded-full bg-gray-300" /> Awaiting Deposit ({formatCurrency(pendingFundingAmount)})
            </span>
          </div>
        </div>
      </div>

      {/* ── Milestones List Section ───────────────────────────────────────── */}
      <div className="bg-white rounded-3xl p-8 border border-gray-200/80 shadow-sm space-y-6">
        <div>
          <h2 className="text-xl font-black text-gray-900 tracking-tight">Milestone Tasks & Escrow Status</h2>
          <p className="text-xs text-gray-500 mt-0.5">
            You can submit deliverables for review on milestones that have been funded into escrow.
          </p>
        </div>

        {milestones.length === 0 ? (
          <div className="text-center py-12 bg-gray-50 rounded-2xl border border-dashed border-gray-200 space-y-3">
            <div className="w-12 h-12 bg-primary-100 rounded-2xl flex items-center justify-center text-primary-600 mx-auto animate-pulse">
              <Clock className="w-6 h-6" />
            </div>
            <h3 className="text-base font-bold text-gray-900">Milestone Setup Pending by Client</h3>
            <p className="text-xs text-gray-500 max-w-md mx-auto font-semibold">
              Please wait for the client to propose the milestone schedule. You will be notified to review and accept the contract once proposed.
            </p>

            {draftMilestones.length > 0 && (
              <div className="max-w-md mx-auto mt-6 text-left border border-gray-150 rounded-2xl bg-white p-4 space-y-3 shadow-sm animate-in fade-in slide-in-from-bottom-2 duration-200">
                <p className="text-[11px] font-bold text-gray-400 uppercase tracking-wider flex items-center gap-1.5">
                  <Sparkles className="w-3.5 h-3.5 text-primary-600 animate-pulse" /> Live Client Draft Preview
                </p>
                <div className="divide-y divide-gray-100 max-h-48 overflow-y-auto pr-1">
                  {draftMilestones.map((m, idx) => (
                    <div key={idx} className="py-2.5 first:pt-0 last:pb-0 text-xs">
                      <div className="flex justify-between items-center font-bold text-gray-900">
                        <span>{m.title || `Milestone ${idx + 1}`}</span>
                        <span>{formatCurrency(m.amount)}</span>
                      </div>
                      {m.description && <p className="text-[10px] text-gray-500 font-semibold mt-0.5">{m.description}</p>}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-gray-100 text-[11px] font-bold text-gray-400 uppercase tracking-wider">
                  <th className="py-3.5 px-4">#</th>
                  <th className="py-3.5 px-4">Milestone Title & Scope</th>
                  <th className="py-3.5 px-4">Amount ($)</th>
                  <th className="py-3.5 px-4">Due Date</th>
                  <th className="py-3.5 px-4">Escrow Status</th>
                  <th className="py-3.5 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100 text-sm">
                {milestones.map((m, index) => {
                  const isPaid = m.status === 'APPROVED' || m.status === 'PAID'
                  const isSubmitted = m.status === 'SUBMITTED'
                  const isOverdue = m.status === 'OVERDUE'
                  const isRefunded = m.status === 'REFUNDED'
                  const isFunded = m.status === 'IN_PROGRESS' || m.status === 'FUNDED'
                  const isPending = m.status === 'PENDING'

                  return (
                    <tr key={m.id} className="hover:bg-gray-50/80 transition-colors">
                      <td className="py-4 px-4 font-bold text-gray-400 text-xs">
                        {index + 1}
                      </td>

                      <td className="py-4 px-4 max-w-xs sm:max-w-md">
                        <p className="font-bold text-gray-900">{m.title}</p>
                        {m.description && (
                          <p className="text-xs text-gray-500 mt-0.5 line-clamp-2">{m.description}</p>
                        )}
                        {!isPaid && !isSubmitted && isOverdue && (
                          <div className="mt-2 p-2.5 bg-rose-50 rounded-xl text-xs text-rose-900 border border-rose-200 flex items-center gap-1.5">
                            <AlertTriangle className="w-3.5 h-3.5 text-rose-600 flex-shrink-0" />
                            <span className="font-semibold">Overdue: Submit now to avoid client escrow refund & termination.</span>
                          </div>
                        )}
                        {!isPaid && !isSubmitted && m.client_feedback && (
                          <div className="mt-2 p-2.5 bg-amber-50 rounded-xl text-xs text-amber-900 border border-amber-200">
                            <span className="font-bold flex items-center gap-1"><AlertTriangle className="w-3.5 h-3.5 text-amber-600" /> Revision Requested:</span>
                            <p className="mt-1 text-[11px] text-amber-800 bg-white/50 p-2 rounded-lg border border-amber-100">{m.client_feedback}</p>
                          </div>
                        )}
                      </td>

                      <td className="py-4 px-4 font-black text-gray-900 whitespace-nowrap">
                        {formatCurrency(m.amount)}
                      </td>

                      <td className="py-4 px-4 text-xs font-semibold text-gray-600 whitespace-nowrap">
                        {m.due_date ? formatDate(m.due_date) : 'Flexible'}
                      </td>

                      <td className="py-4 px-4 whitespace-nowrap">
                        {isPaid && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
                            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" /> Released to You
                          </span>
                        )}
                        {isSubmitted && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold bg-amber-50 text-amber-700 border border-amber-200">
                            <Clock className="w-3.5 h-3.5 text-amber-600" /> Under Client Review
                          </span>
                        )}
                        {isFunded && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold bg-indigo-50 text-indigo-700 border border-indigo-200">
                            <Lock className="w-3.5 h-3.5 text-indigo-600" /> Escrow Funded (Safe to Work)
                          </span>
                        )}
                        {isOverdue && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold bg-rose-50 text-rose-700 border border-rose-200">
                            <AlertTriangle className="w-3.5 h-3.5 text-rose-600" /> Overdue (Action Required)
                          </span>
                        )}
                        {isRefunded && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold bg-slate-100 text-slate-600 border border-slate-200">
                            Refunded to Client
                          </span>
                        )}
                        {isPending && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold bg-gray-100 text-gray-500 border border-gray-200">
                            Awaiting Escrow Deposit
                          </span>
                        )}
                      </td>

                      <td className="py-4 px-4 text-right whitespace-nowrap">
                        {(isFunded || isOverdue) && (
                          <button
                            onClick={() => navigate(`/freelancer/worklogs/${contractId}?milestone=${m.id}`)}
                            className={`px-3.5 py-1.5 text-white text-xs font-bold rounded-xl shadow-sm transition-all flex items-center gap-1.5 ml-auto cursor-pointer ${isOverdue ? 'bg-rose-600 hover:bg-rose-700' : 'bg-primary-600 hover:bg-primary-700'}`}
                          >
                            <FileText className="w-3.5 h-3.5" /> {isOverdue ? 'Submit Overdue Work' : 'Log Work / Submit Deliverable'}
                          </button>
                        )}

                        {isPending && (
                          <span className="text-xs font-semibold text-gray-400">
                            Awaiting client funding
                          </span>
                        )}

                        {isSubmitted && (
                          <span className="text-xs font-semibold text-amber-600">
                            Review pending
                          </span>
                        )}

                        {isPaid && (() => {
                          const pdfLink = m.deliverable_description?.includes('| Link:')
                            ? m.deliverable_description.split('| Link:')[1]?.trim()
                            : null
                          return pdfLink ? (
                            <a
                              href={pdfLink}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 text-xs font-bold rounded-xl border border-emerald-200 transition-all"
                            >
                              <Download className="w-3.5 h-3.5" /> Download PDF
                            </a>
                          ) : (
                            <span className="text-xs font-bold text-emerald-600">
                              Payment Received ✓
                            </span>
                          )
                        })()}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* ── Submit Milestone Modal ───────────────────────────────────────── */}
      {showSubmitModal && selectedMilestone && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-3xl w-full max-w-lg p-6 shadow-2xl space-y-5 relative animate-in fade-in zoom-in-95 duration-150">
            <button
              onClick={() => setShowSubmitModal(false)}
              className="absolute top-5 right-5 text-gray-400 hover:text-gray-600 p-1 rounded-lg"
            >
              <X className="w-5 h-5" />
            </button>

            <div>
              <h3 className="text-lg font-bold text-gray-900">Submit Milestone Work</h3>
              <p className="text-xs text-gray-500 mt-0.5">{selectedMilestone.title} ({formatCurrency(selectedMilestone.amount)})</p>
            </div>

            <form onSubmit={handleSubmitDeliverable} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-gray-700 mb-1">Deliverable Notes & Summary</label>
                <textarea
                  rows={4}
                  required
                  value={submitForm.deliverable_description}
                  onChange={(e) => setSubmitForm({ ...submitForm, deliverable_description: e.target.value })}
                  placeholder="Describe what you completed, implementation details, and verification steps..."
                  className="w-full p-3 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-primary-500"
                />
              </div>

              <div className="space-y-3">
                <div>
                  <label className="block text-xs font-bold text-gray-700 mb-1">GitHub / Google Drive / Figma Link (Optional)</label>
                  <input
                    type="url"
                    value={submitForm.files_link}
                    onChange={(e) => setSubmitForm({ ...submitForm, files_link: e.target.value })}
                    placeholder="https://github.com/... or https://figma.com/..."
                    className="w-full p-2.5 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-primary-500"
                  />
                </div>

                <div className="relative flex py-1 items-center">
                  <div className="flex-grow border-t border-gray-200"></div>
                  <span className="flex-shrink mx-4 text-gray-400 text-[10px] font-bold uppercase tracking-wider">OR Upload File</span>
                  <div className="flex-grow border-t border-gray-200"></div>
                </div>

                <div>
                  <label className="block text-xs font-bold text-gray-700 mb-1">Upload Screenshot / PDF Proof</label>
                  <div className="mt-1 flex justify-center px-6 pt-5 pb-6 border-2 border-gray-300 border-dashed rounded-2xl hover:border-primary-500 transition-colors bg-gray-50/50">
                    <div className="space-y-1 text-center">
                      <Upload className="mx-auto h-8 w-8 text-gray-400" />
                      {uploadingFile ? (
                        <div className="w-48 mx-auto mt-2">
                          <div className="flex items-center justify-between text-[10px] text-gray-500 mb-1">
                            <span>Uploading proof...</span>
                            <span className="font-bold text-primary-650">{uploadProgress}%</span>
                          </div>
                          <div className="w-full bg-gray-200 h-1.5 rounded-full overflow-hidden">
                            <div
                              className="bg-primary-605 h-full rounded-full transition-all duration-300"
                              style={{ width: `${uploadProgress}%` }}
                            />
                          </div>
                        </div>
                      ) : (
                        <>
                          <div className="flex text-xs text-gray-600 justify-center">
                            <label className="relative cursor-pointer bg-white rounded-md font-bold text-primary-600 hover:text-primary-500 focus-within:outline-none focus-within:ring-2 focus-within:ring-offset-2 focus-within:ring-primary-500">
                              <span>Choose a file</span>
                              <input
                                type="file"
                                accept="image/*,application/pdf"
                                disabled={uploadingFile}
                                onChange={handleFileUpload}
                                className="sr-only"
                              />
                            </label>
                            <p className="pl-1">or drag and drop</p>
                          </div>
                          <p className="text-[10px] text-gray-400">PNG, JPG, GIF, PDF up to 10MB</p>
                        </>
                      )}
                      {submitForm.files_link && submitForm.files_link.includes('worklogs/uploads/') && (
                        <p className="text-[10px] text-emerald-600 font-semibold mt-2 break-all">
                          Selected File: {submitForm.files_link.split('/').pop()}
                        </p>
                      )}
                    </div>
                  </div>
                </div>
              </div>

              <div className="p-3 bg-indigo-50 rounded-xl text-[11px] text-indigo-800 border border-indigo-100">
                Once submitted, the client will review your deliverables and release the escrow funds.
              </div>

              <button
                type="submit"
                disabled={actionLoading}
                className="w-full py-2.5 bg-primary-600 hover:bg-primary-700 text-white rounded-xl text-xs font-bold transition-all shadow-sm flex items-center justify-center gap-1.5"
              >
                {actionLoading ? 'Submitting...' : 'Submit to Client for Approval'}
              </button>
            </form>
          </div>
        </div>
      )}

      {/* ── Raise Dispute Modal ─────────────────────────────────────────── */}
      {showDisputeModal && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-3xl w-full max-w-md p-6 shadow-2xl space-y-5 relative animate-in fade-in zoom-in-95 duration-150">
            <button
              onClick={() => setShowDisputeModal(false)}
              className="absolute top-5 right-5 text-gray-400 hover:text-gray-600 p-1 rounded-lg"
            >
              <X className="w-5 h-5" />
            </button>

            <div className="flex items-center gap-3">
              <div className="w-10 h-10 bg-amber-50 rounded-xl flex items-center justify-center text-amber-600">
                <AlertTriangle className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-lg font-bold text-gray-900">Raise Dispute</h3>
                <p className="text-xs text-gray-500">Contract #{contract.id}</p>
              </div>
            </div>

            <form onSubmit={handleRaiseDispute} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-gray-700 mb-1">Dispute Reason</label>
                <select
                  value={disputeForm.reason}
                  onChange={(e) => setDisputeForm({ ...disputeForm, reason: e.target.value })}
                  className="w-full p-2.5 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-primary-500 font-semibold"
                >
                  <option value="PAYMENT_DELAY">Client has not released approved payment</option>
                  <option value="SCOPE_CREEP">Client is requesting work outside agreed scope</option>
                  <option value="UNRESPONSIVE">Client is unresponsive</option>
                  <option value="OTHER">Other issue</option>
                </select>
              </div>

              <div>
                <label className="block text-xs font-bold text-gray-700 mb-1">Details & Evidence</label>
                <textarea
                  rows={4}
                  required
                  value={disputeForm.description}
                  onChange={(e) => setDisputeForm({ ...disputeForm, description: e.target.value })}
                  placeholder="Explain the issue in detail..."
                  className="w-full p-3 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-primary-500"
                />
              </div>

              <button
                type="submit"
                disabled={actionLoading}
                className="w-full py-2.5 bg-amber-600 hover:bg-amber-700 text-white rounded-xl text-xs font-bold transition-all shadow-sm"
              >
                {actionLoading ? 'Submitting...' : 'Submit Dispute to Support'}
              </button>
            </form>
          </div>
        </div>
      )}

      {/* ── Rate Client Pop-up Modal ────────────────────────────────────────── */}
      {showRatingModal && (
        <div className="fixed inset-0 z-[9999] bg-black/70 backdrop-blur-md flex items-center justify-center p-4 animate-in fade-in duration-200">
          <div className="bg-white rounded-3xl p-8 max-w-md w-full shadow-2xl border border-gray-100 text-center space-y-5 relative animate-in zoom-in-95 duration-200">
            <button
              type="button"
              onClick={() => setShowRatingModal(false)}
              className="absolute top-5 right-5 text-gray-400 hover:text-gray-600 p-1 rounded-lg cursor-pointer"
            >
              <X className="w-5 h-5" />
            </button>

            <div className="w-16 h-16 mx-auto rounded-2xl bg-amber-50 border border-amber-200 text-amber-500 flex items-center justify-center shadow-lg shadow-amber-500/10">
              <Star className="w-9 h-9 fill-amber-400 stroke-amber-500" />
            </div>

            <div className="space-y-1.5">
              <span className="text-[11px] font-black uppercase tracking-wider text-emerald-600 bg-emerald-50 border border-emerald-200 px-3 py-1 rounded-full">
                Contract Completed
              </span>
              <h3 className="text-xl font-extrabold text-gray-900 pt-1">
                Rate Your Client Experience
              </h3>
              <p className="text-xs text-gray-500 leading-relaxed max-w-sm mx-auto">
                All milestones for <strong className="text-gray-800">{project.title || 'this project'}</strong> are complete. Rate your experience working with <strong className="text-gray-800">{clientName}</strong>.
              </p>
            </div>

            <div className="py-1">
              <div className="flex items-center justify-center gap-2">
                {[1, 2, 3, 4, 5].map((starVal) => {
                  const isHighlighted = starVal <= (hoverRating || selectedRating)
                  return (
                    <button
                      key={starVal}
                      type="button"
                      onMouseEnter={() => setHoverRating(starVal)}
                      onMouseLeave={() => setHoverRating(0)}
                      onClick={() => setSelectedRating(starVal)}
                      className="p-1 focus:outline-none transition-transform hover:scale-125 active:scale-90 cursor-pointer"
                    >
                      <Star
                        className={`w-10 h-10 transition-colors ${
                          isHighlighted
                            ? 'fill-amber-400 text-amber-400 drop-shadow-sm'
                            : 'text-gray-200 fill-gray-100'
                        }`}
                      />
                    </button>
                  )
                })}
              </div>
              <p className="text-xs font-bold text-amber-600 mt-2">
                {selectedRating === 5 && '★★★★★ 5 Stars — Exceptional Client!'}
                {selectedRating === 4 && '★★★★☆ 4 Stars — Very Good Experience'}
                {selectedRating === 3 && '★★★☆☆ 3 Stars — Good / Satisfactory'}
                {selectedRating === 2 && '★★☆☆☆ 2 Stars — Challenging Communication'}
                {selectedRating === 1 && '★☆☆☆☆ 1 Star — Unsatisfactory'}
              </p>
            </div>

            <textarea
              rows={3}
              value={reviewText}
              onChange={(e) => setReviewText(e.target.value)}
              placeholder="Optional feedback on communication, clarity, and payment promptness..."
              className="w-full p-3 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-amber-400 text-left"
            />

            <div className="flex gap-2.5 pt-1">
              <button
                type="button"
                onClick={() => setShowRatingModal(false)}
                className="px-4 py-3 rounded-2xl bg-gray-100 hover:bg-gray-200 text-gray-700 font-bold text-xs transition-colors cursor-pointer"
              >
                Later
              </button>
              <button
                type="button"
                disabled={submittingRating || selectedRating < 1}
                onClick={handleSubmitClientRating}
                className="flex-1 py-3 px-6 rounded-2xl bg-amber-500 hover:bg-amber-600 text-white font-bold text-sm shadow-lg shadow-amber-500/25 transition-all flex items-center justify-center gap-2 disabled:opacity-50 cursor-pointer"
              >
                {submittingRating ? (
                  <>
                    <RefreshCw className="w-4 h-4 animate-spin" />
                    Submitting...
                  </>
                ) : (
                  <>
                    <Star className="w-4 h-4 fill-white" />
                    Submit {selectedRating}-Star Rating
                  </>
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
