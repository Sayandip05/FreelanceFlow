import { useState, useEffect, useRef } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import {
  ArrowLeft, ShieldCheck, CheckCircle2, Clock, AlertTriangle,
  IndianRupee, User, MessageSquare, Plus, Download,
  ExternalLink, ChevronRight, FileText, Check, X,
  CreditCard, Sparkles, RefreshCw, AlertCircle, Calendar,
  Briefcase, Send, Lock, Unlock, Eye, Wallet, Star
} from 'lucide-react'
import { contractsAPI, reviewsAPI } from '../../api/bids'
import { paymentsAPI } from '../../api/payments'
import { deliverableAPI } from '../../api/worklogs'
import api from '../../api/axiosConfig'
import { useNotifications } from '../../context/NotificationContext'
import { useAuth } from '../../context/AuthContext'
import { useToast, useConfirm } from '../../context/ModalToastContext'
import { formatCurrency } from '../../utils/formatCurrency'
import { formatDate } from '../../utils/formatDate'
import { getWebSocketUrl } from '../../utils/websocket'
import { DetailPageSkeleton } from '../../components/common/Skeleton'

export default function ClientContractDetailPage() {
  const { contractId } = useParams()
  const navigate = useNavigate()
  const { user } = useAuth()
  const toast = useToast()
  const confirm = useConfirm()

  // State
  const [contract, setContract] = useState(null)
  const [milestones, setMilestones] = useState([])
  const [deliverables, setDeliverables] = useState([])
  const [reports, setReports] = useState([])
  const { setPdfReadyUrl } = useNotifications() || {}
  const [loading, setLoading] = useState(true)
  const [actionLoading, setActionLoading] = useState(false)
  const [revisionFeedback, setRevisionFeedback] = useState('')

  // Mandatory Post-Completion 5-Star Review State
  const [existingReview, setExistingReview] = useState(null)
  const [showMandatoryRatingModal, setShowMandatoryRatingModal] = useState(false)
  const [selectedRating, setSelectedRating] = useState(5)
  const [hoverRating, setHoverRating] = useState(0)
  const [submittingRating, setSubmittingRating] = useState(false)

  // Modals & Drawers
  const [showMilestoneModal, setShowMilestoneModal] = useState(false)
  const [showDisputeModal, setShowDisputeModal] = useState(false)
  const [showTerminateModal, setShowTerminateModal] = useState(false)
  const [selectedMilestone, setSelectedMilestone] = useState(null)
  const [showReviewModal, setShowReviewModal] = useState(false)

  // Payment Choice Modal State
  const [showPaymentChoiceModal, setShowPaymentChoiceModal] = useState(false)
  const [milestoneToFund, setMilestoneToFund] = useState(null)
  const [walletBalance, setWalletBalance] = useState(0.00)

  // Equal distribution generator state
  const [milestoneCount, setMilestoneCount] = useState(3)
  const [milestoneInterval, setMilestoneInterval] = useState('monthly') // 'monthly' | 'biweekly' | 'custom'
  const [generatedMilestones, setGeneratedMilestones] = useState([])
  const [customMilestonesList, setCustomMilestonesList] = useState([])
  const [activeSetupTab, setActiveSetupTab] = useState('auto') // 'auto' | 'manual'

  // Custom milestone form state
  const [customMilestone, setCustomMilestone] = useState({
    title: '',
    description: '',
    amount: '',
    due_date: '',
  })

  // Dispute form state
  const [disputeForm, setDisputeForm] = useState({
    reason: 'QUALITY_ISSUE',
    description: '',
  })

  // Termination explanation
  const [terminateExplanation, setTerminateExplanation] = useState('')

  // Overdue escrow refund modal state
  const [milestoneToRefund, setMilestoneToRefund] = useState(null)
  const [refundReason, setRefundReason] = useState('')
  const [showRefundModal, setShowRefundModal] = useState(false)



  const wsRef = useRef(null)
  const draftWsRef = useRef(null)

  // Establish draft websocket
  useEffect(() => {
    if (!showMilestoneModal || !contractId) {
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

    return () => {
      ws.close()
    }
  }, [showMilestoneModal, contractId])

  const broadcastDraft = (list) => {
    if (draftWsRef.current && draftWsRef.current.readyState === WebSocket.OPEN) {
      draftWsRef.current.send(JSON.stringify({
        type: 'draft_update',
        milestones: list
      }))
    }
  }

  useEffect(() => {
    if (activeSetupTab === 'auto') {
      broadcastDraft(generatedMilestones)
    }
  }, [generatedMilestones, activeSetupTab])

  useEffect(() => {
    if (activeSetupTab === 'manual') {
      broadcastDraft(customMilestonesList)
    }
  }, [customMilestonesList, activeSetupTab])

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
          'worklog_update', 'ai_draft_pdf_ready',
        ]
        if (milestoneEvents.includes(data.type)) {
          loadContractData(false)
        }
      } catch {}
    }

    ws.onerror = () => ws.close()

    return () => {
      ws.close()
    }
  }, [contractId])

  const loadContractData = async (isInitial = true) => {
    if (isInitial) setLoading(true)
    try {
      const [contractRes, milestonesRes, deliverablesRes, reportsRes, reviewsRes] = await Promise.allSettled([
        contractsAPI.getContractDetail(contractId),
        paymentsAPI.getMilestones(contractId),
        deliverableAPI.getDeliverables(contractId),
        api.get(`/worklogs/reports/?contract=${contractId}`),
        reviewsAPI.getContractReviews(contractId),
      ])

      let loadedContract = null
      if (contractRes.status === 'fulfilled') {
        loadedContract = contractRes.value.data
        setContract(loadedContract)
      }

      let ms = []
      if (milestonesRes.status === 'fulfilled') {
        ms = milestonesRes.value.data?.results || milestonesRes.value.data || []
        setMilestones(ms)
      }

      if (deliverablesRes.status === 'fulfilled') {
        setDeliverables(deliverablesRes.value.data?.results || deliverablesRes.value.data || [])
      }
      if (reportsRes.status === 'fulfilled') {
        setReports(reportsRes.value.data?.results || reportsRes.value.data || [])
      }

      // Check if client already reviewed this contract
      let clientReview = null
      if (reviewsRes.status === 'fulfilled') {
        const rList = reviewsRes.value.data?.results || reviewsRes.value.data || []
        clientReview = rList.find((r) => r.reviewer_type === 'CLIENT') || null
        setExistingReview(clientReview)
      }

      // If all milestones released / 100% completed and no client review, show mandatory 5-star modal
      const allMilestonesReleased = ms.length > 0 && ms.every((m) => m.status === 'APPROVED' || m.status === 'PAID')
      if (allMilestonesReleased && !clientReview) {
        setShowMandatoryRatingModal(true)
      }
    } catch (e) {
      console.error('Error loading contract data:', e)
    } finally {
      if (isInitial) setLoading(false)
    }
  }

  const handleSubmitRating = async () => {
    if (!selectedRating || selectedRating < 1) {
      toast.warning('Please select a star rating from 1 to 5 stars.')
      return
    }

    setSubmittingRating(true)
    try {
      await reviewsAPI.createReview({
        contract_id: parseInt(contractId, 10),
        rating: selectedRating,
        review_text: '',
      })
      toast.success(`Thank you! Your ${selectedRating}-star rating has been recorded.`, 'Rating Submitted')
      setShowMandatoryRatingModal(false)
      loadContractData(false)
    } catch (err) {
      console.error('Error submitting rating:', err)
      toast.error(err.response?.data?.error || err.response?.data?.message || 'Failed to submit rating.')
    } finally {
      setSubmittingRating(false)
    }
  }

  /* ── Calculations & Metrics ──────────────────────────────────────────────── */
  const totalBudget = parseFloat(contract?.agreed_amount || contract?.project?.budget || 0)
  
  // Total milestone sums
  const totalMilestonesAmount = milestones.reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)
  const releasedAmount = milestones
    .filter((m) => m.status === 'APPROVED' || m.status === 'PAID')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)
  
  const inEscrowAmount = milestones
    .filter((m) => m.status === 'IN_PROGRESS' || m.status === 'OVERDUE' || m.status === 'SUBMITTED')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)

  const totalRefundableEscrow = milestones
    .filter((m) => m.status === 'IN_PROGRESS' || m.status === 'OVERDUE')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)

  const handleConfirmOverdueRefund = async (e) => {
    e.preventDefault()
    if (!milestoneToRefund) return
    setActionLoading(true)
    try {
      const res = await paymentsAPI.claimOverdueRefund(milestoneToRefund.id, refundReason.trim())
      toast.success(
        `Refunded ${formatCurrency(res.data?.refunded_amount || totalRefundableEscrow)} to Client Wallet. Contract terminated.`
      )
      setShowRefundModal(false)
      setMilestoneToRefund(null)
      setRefundReason('')
      await loadContractData(false)
    } catch (err) {
      toast.error(err.response?.data?.error || 'Could not claim overdue escrow refund.')
    } finally {
      setActionLoading(false)
    }
  }

  const pendingFundingAmount = milestones
    .filter((m) => m.status === 'PENDING')
    .reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)

  const progressPercent = totalBudget > 0 ? Math.min(100, Math.round((releasedAmount / totalBudget) * 100)) : 0

  // Populates equal distribution milestones locally when counts or settings change
  useEffect(() => {
    if (!totalBudget || totalBudget <= 0) return
    const count = parseInt(milestoneCount, 10) || 1
    const baseAmount = Math.floor((totalBudget / count) * 100) / 100
    const lastAmount = parseFloat((totalBudget - (baseAmount * (count - 1))).toFixed(2))
    const now = new Date()

    const list = Array.from({ length: count }, (_, i) => {
      const dueDate = new Date(now)
      if (milestoneInterval === 'monthly') {
        dueDate.setMonth(dueDate.getMonth() + (i + 1))
      } else if (milestoneInterval === 'biweekly') {
        dueDate.setDate(dueDate.getDate() + (i + 1) * 14)
      } else {
        dueDate.setDate(dueDate.getDate() + (i + 1) * 30)
      }
      return {
        title: `Milestone ${i + 1}`,
        description: '',
        amount: i === count - 1 ? lastAmount : baseAmount,
        due_date: dueDate.toISOString().split('T')[0]
      }
    })
    setGeneratedMilestones(list)
  }, [milestoneCount, milestoneInterval, totalBudget, showMilestoneModal])

  /* ── Milestone Proposal Submitter ─────────────────────────────────────────── */
  const handleProposeSchedule = async (milestonesList) => {
    if (milestonesList.length === 0) {
      toast.warning('Please add at least one milestone.')
      return
    }

    const totalSum = milestonesList.reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)
    if (Math.abs(totalSum - totalBudget) > 0.01) {
      toast.warning(`The total milestone amount (${formatCurrency(totalSum)}) must sum exactly to the contract budget (${formatCurrency(totalBudget)}).`)
      return
    }

    for (let i = 0; i < milestonesList.length; i++) {
      if (!milestonesList[i].title?.trim()) {
        toast.warning(`Milestone ${i + 1} is missing a title.`)
        return
      }
      if (!milestonesList[i].description?.trim()) {
        toast.warning(`Milestone ${i + 1} is missing a description.`)
        return
      }
    }

    setActionLoading(true)
    try {
      await contractsAPI.proposeMilestones(contractId, milestonesList)
      await loadContractData()
      setShowMilestoneModal(false)
      setCustomMilestonesList([])
      toast.success('Milestone schedule proposed successfully!')
    } catch (e) {
      console.error(e)
      toast.error(e.response?.data?.error || 'Failed to propose milestones.')
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Add Custom Single Milestone (Local) ─────────────────────────────────── */
  const handleAddLocalCustomMilestone = (e) => {
    e.preventDefault()
    if (!customMilestone.title?.trim()) {
      toast.warning('Please enter a milestone title.')
      return
    }
    if (!customMilestone.description?.trim()) {
      toast.warning('Please enter a milestone description.')
      return
    }
    if (!customMilestone.amount || parseFloat(customMilestone.amount) <= 0) {
      toast.warning('Please enter a valid amount.')
      return
    }

    const currentTotal = customMilestonesList.reduce((sum, m) => sum + parseFloat(m.amount || 0), 0)
    const newAmount = parseFloat(customMilestone.amount)
    if (currentTotal + newAmount > totalBudget + 0.01) {
      toast.warning(`Cannot add milestone. Total allocated (${formatCurrency(currentTotal + newAmount)}) exceeds contract budget (${formatCurrency(totalBudget)}).`)
      return
    }

    setCustomMilestonesList([
      ...customMilestonesList,
      {
        title: customMilestone.title.trim(),
        description: customMilestone.description.trim(),
        amount: newAmount,
        due_date: customMilestone.due_date || null
      }
    ])
    setCustomMilestone({ title: '', description: '', amount: '', due_date: '' })
  }

  const handleRemoveLocalCustomMilestone = (idx) => {
    setCustomMilestonesList(customMilestonesList.filter((_, i) => i !== idx))
  }

  /* ── Fund Milestone Escrow (With Wallet Options) ───────────────────────────── */
  const triggerFundMilestone = async (milestone) => {
    setActionLoading(true)
    try {
      const res = await paymentsAPI.getClientWallet()
      setWalletBalance(res.data.balance)
      setMilestoneToFund(milestone)
      setShowPaymentChoiceModal(true)
    } catch (e) {
      console.error('Failed to load wallet balance, using direct gateway fallback', e)
      handleFundMilestoneDirect(milestone)
    } finally {
      setActionLoading(false)
    }
  }

  const handleFundMilestoneFromWallet = async () => {
    if (!milestoneToFund) return
    setActionLoading(true)
    try {
      await paymentsAPI.fundMilestoneFromWallet(milestoneToFund.id)
      toast.success(`Milestone "${milestoneToFund.title}" funded in Escrow using platform wallet balance!`)
      setShowPaymentChoiceModal(false)
      loadContractData()
    } catch (e) {
      toast.error(e.response?.data?.error || 'Failed to fund milestone from wallet.')
    } finally {
      setActionLoading(false)
    }
  }

  const handleFundMilestoneTopUp = async (deficit) => {
    if (!milestoneToFund) return
    setActionLoading(true)
    try {
      const res = await paymentsAPI.depositClientWallet(deficit, milestoneToFund.id)
      const { order_id, is_mock, amount } = res.data

      if (is_mock) {
        // Direct simulation success
        await paymentsAPI.confirmClientDeposit(order_id, `pay_mock_${Math.random().toString(36).substr(2, 9)}`)
        toast.success(`Successfully topped up ${formatCurrency(deficit)} and secured milestone "${milestoneToFund.title}"!`)
        setShowPaymentChoiceModal(false)
        loadContractData()
      } else {
        const options = {
          key: import.meta.env.VITE_RAZORPAY_KEY_ID || 'rzp_test_TSUnxYrEPrLAdv',
          amount: Math.round(amount * 100),
          currency: 'INR',
          name: 'FreelanceFlow',
          description: `Top-up and fund milestone: ${milestoneToFund.title}`,
          order_id: order_id,
          handler: async (response) => {
            try {
              await paymentsAPI.confirmClientDeposit(
                order_id,
                response.razorpay_payment_id,
                response.razorpay_signature
              )
              toast.success(`Successfully topped up and secured milestone "${milestoneToFund.title}" in Escrow!`)
              setShowPaymentChoiceModal(false)
              loadContractData()
            } catch (err) {
              toast.error('Failed to confirm deposit. Please contact support.')
            }
          },
          prefill: {
            name: user?.full_name || user?.email || '',
            email: user?.email || '',
          },
          theme: { color: '#4F46E5' },
          modal: {
            ondismiss: () => {
              setActionLoading(false)
            }
          }
        }
        if (!window.Razorpay) {
          toast.error('Payment checkout is unavailable. Please refresh and try again.')
          return
        }
        const rzp = new window.Razorpay(options)
        rzp.open()
      }
    } catch (err) {
      toast.error(err.response?.data?.error || 'Failed to initiate top-up.')
    } finally {
      setActionLoading(false)
    }
  }

  const handleFundMilestoneDirect = async (milestone) => {
    setActionLoading(true)
    try {
      const res = await paymentsAPI.fundMilestone(milestone.id)
      const paymentData = res.data?.payment

      const isMockOrAlreadyEscrowed =
        paymentData?.status === 'ESCROWED' ||
        paymentData?.razorpay_order_id?.startsWith('order_mock_')

      if (isMockOrAlreadyEscrowed) {
        toast.success(`Milestone "${milestone.title}" funded in Escrow (${formatCurrency(milestone.amount)})! Safe escrow activated.`)
        await loadContractData()
        return
      }

      if (!window.Razorpay || !paymentData?.razorpay_order_id) {
        toast.error('Payment checkout is unavailable. Please refresh and try again.')
        return
      }

      const options = {
        key: import.meta.env.VITE_RAZORPAY_KEY_ID || 'rzp_test_placeholder',
        amount: Math.round(milestone.amount * 100),
        currency: 'INR',
        order_id: paymentData.razorpay_order_id,
        name: 'FreelanceFlow Escrow',
        description: `Escrow funding for: ${milestone.title}`,
        handler: async (response) => {
          try {
            await paymentsAPI.verifyPayment({
              razorpay_order_id: response.razorpay_order_id,
              razorpay_payment_id: response.razorpay_payment_id,
              razorpay_signature: response.razorpay_signature,
            })
            toast.success('Payment secured in Razorpay Escrow! Freelancer can now begin work.')
            loadContractData()
          } catch (verifyErr) {
            toast.error(verifyErr.response?.data?.error || 'Failed to verify payment. Please contact support.')
          }
        },
        theme: { color: '#4F46E5' },
      }
      const rzp = new window.Razorpay(options)
      rzp.open()
    } catch (e) {
      console.error('Escrow funding error:', e)
      toast.error(e.response?.data?.error || 'Failed to initiate escrow funding.')
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Approve & Release Milestone Payment ──────────────────────────────────── */
  const handleApproveMilestone = async (milestoneId) => {
    const ok = await confirm({
      title: 'Approve Milestone & Release Payment',
      message: 'Are you sure you want to approve this milestone and release payment to the freelancer?',
      confirmText: 'Approve & Release',
      type: 'primary',
    })
    if (!ok) return

    setActionLoading(true)
    try {
      await paymentsAPI.releaseMilestone(milestoneId)
      toast.success('Milestone approved! Funds have been released to the freelancer.')
      setShowReviewModal(false)
      loadContractData()
    } catch (e) {
      console.error('Approval error:', e)
      toast.error(e.response?.data?.error || 'Failed to release funds.')
      setShowReviewModal(false)
      loadContractData()
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Reject & Request Revision for Milestone ────────────────────────────────── */
  const handleRejectMilestone = async (milestoneId) => {
    if (!revisionFeedback.trim()) {
      toast.warning('Please specify the changes you require in the feedback box first.')
      return
    }
    const ok = await confirm({
      title: 'Request Changes for Milestone',
      message: 'Are you sure you want to request changes for this milestone? This will notify the freelancer to re-submit.',
      confirmText: 'Request Changes',
      cancelText: 'Keep Reviewing',
      type: 'danger',
    })
    if (!ok) return

    setActionLoading(true)
    try {
      await paymentsAPI.rejectMilestone(milestoneId, revisionFeedback)
      toast.success('Revision request sent successfully to the freelancer!')
      setRevisionFeedback('')
      setShowReviewModal(false)
      loadContractData()
    } catch (e) {
      console.error('Revision request error:', e)
      toast.error(e.response?.data?.error || 'Failed to send revision request. Please try again.')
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
      toast.success('Dispute raised. Our arbitration team will review within 24 hours.')
      setShowDisputeModal(false)
      setDisputeForm({ reason: 'QUALITY_ISSUE', description: '' })
      loadContractData()
    } catch (e) {
      console.error(e)
      toast.error(e.response?.data?.error || e.response?.data?.message || 'Failed to raise dispute.')
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Terminate Contract ──────────────────────────────────────────────────── */
  const handleTerminateContract = async (e) => {
    e.preventDefault()
    if (!terminateExplanation) return
    setActionLoading(true)
    try {
      await paymentsAPI.terminateContract(contractId, 'CLIENT_REQUEST', terminateExplanation)
      toast.success('Contract termination request submitted.')
      setShowTerminateModal(false)
      setTerminateExplanation('')
      loadContractData()
    } catch (e) {
      console.error(e)
      toast.error(e.response?.data?.error || e.response?.data?.message || 'Failed to request contract termination.')
    } finally {
      setActionLoading(false)
    }
  }

  /* ── Download Invoice / Receipt ─────────────────────────────────────────── */
  const handleDownloadReceipt = (milestone) => {
    const projectTitle = contract?.project?.title || contract?.bid?.project?.title || 'Contract'
    const freelancerName = contract?.freelancer
      ? `${contract.freelancer.first_name} ${contract.freelancer.last_name}`
      : 'Freelancer'

    const receiptContent = `
=====================================================
            FREELANCEFLOW PAYMENT RECEIPT
=====================================================
Receipt ID:     REC-${milestone.id}-${Date.now().toString().slice(-6)}
Date:           ${new Date().toLocaleDateString('en-US', { year: 'numeric', month: 'long', day: 'numeric' })}
Contract:       #${contract?.id} - ${projectTitle}
Freelancer:     ${freelancerName}
Milestone:      ${milestone.title}
Amount:         ${formatCurrency(milestone.amount)}
Status:         RELEASED / PAID
Protection:     Razorpay Escrow Verified
=====================================================
Thank you for using FreelanceFlow!
support@freelanceflow.com
=====================================================
`
    const blob = new Blob([receiptContent], { type: 'text/plain' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `Receipt_Milestone_${milestone.id}_FreelanceFlow.txt`
    a.click()
    URL.revokeObjectURL(url)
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
        <p className="text-sm text-gray-500">The requested contract could not be located or you don't have access.</p>
        <button onClick={() => navigate('/client/contracts')} className="px-5 py-2.5 bg-indigo-600 text-white rounded-xl text-sm font-bold">
          Return to Contracts
        </button>
      </div>
    )
  }

  const project = contract.project || contract.bid?.project || {}
  const freelancer = contract.freelancer || contract.bid?.freelancer || {}
  const freelancerName = `${freelancer.first_name || ''} ${freelancer.last_name || ''}`.trim() || freelancer.email?.split('@')[0] || 'Freelancer'
  const client = contract.client || contract.bid?.project?.client || {}
  const clientName = `${client.first_name || ''} ${client.last_name || ''}`.trim() || 'Client'
  const startDate = contract.start_date ? formatDate(contract.start_date) : '—'
  const deadline = project.deadline ? formatDate(project.deadline) : 'Flexible'

  return (
    <div className="space-y-8 max-w-7xl mx-auto pb-12">
      {/* ── Back button & Top bar ────────────────────────────────────────── */}
      <div className="flex items-center justify-between">
        <button
          onClick={() => navigate('/client/contracts')}
          className="inline-flex items-center gap-2 text-sm font-bold text-gray-600 hover:text-indigo-600 transition-colors"
        >
          <ArrowLeft className="w-4 h-4" /> Back to All Contracts
        </button>

        <div className="flex items-center gap-2">
          <button
            onClick={() => setShowDisputeModal(true)}
            className="px-3.5 py-1.5 text-xs font-semibold text-amber-700 bg-amber-50 hover:bg-amber-100 border border-amber-200 rounded-xl transition-colors flex items-center gap-1.5"
          >
            <AlertTriangle className="w-3.5 h-3.5 text-amber-600" /> Raise Dispute
          </button>
          <button
            onClick={() => setShowTerminateModal(true)}
            className="px-3.5 py-1.5 text-xs font-semibold text-red-600 hover:bg-red-50 border border-red-200 rounded-xl transition-colors"
          >
            Terminate
          </button>
        </div>
      </div>

      {/* ── Proposal Pending Acceptance Banner ──────────────────────────────────── */}
      {contract.status === 'PENDING_ACCEPTANCE' && (
        <div className="bg-gradient-to-r from-amber-50 to-orange-50 border border-amber-100 rounded-3xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-6 shadow-sm">
          <div className="space-y-1">
            <h3 className="text-base font-bold text-gray-900 flex items-center gap-2">
              <Clock className="w-5 h-5 text-amber-600 animate-pulse" />
              Awaiting Freelancer Acceptance
            </h3>
            <p className="text-xs text-gray-500 max-w-2xl">
              You have accepted the freelancer's bid and proposed this contract. You will be able to fund milestones once the freelancer accepts this proposal.
            </p>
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
              <span className="inline-flex items-center gap-1 text-xs font-bold text-indigo-700 bg-indigo-50 px-2.5 py-0.5 rounded-lg border border-indigo-100">
                <ShieldCheck className="w-3.5 h-3.5" /> Razorpay Escrow Protected
              </span>
            </div>

            <h1 className="text-2xl sm:text-3xl font-black text-gray-900 tracking-tight">
              {project.title || `Contract #${contract.id}`}
            </h1>
            <p className="text-xs text-gray-500 flex items-center gap-2">
              <Calendar className="w-3.5 h-3.5 text-gray-400" /> Started on {startDate} · Target Deadline: {deadline}
            </p>
          </div>

          {/* Parties involved */}
          <div className="flex items-center gap-4 bg-gray-50/80 p-4 rounded-2xl border border-gray-100 flex-shrink-0">
            {/* Freelancer */}
            <div className="flex items-center gap-3">
              {freelancer.profile_photo ? (
                <img src={freelancer.profile_photo} alt={freelancerName} className="w-10 h-10 rounded-full object-cover border border-gray-200" />
              ) : (
                <div className="w-10 h-10 rounded-full bg-indigo-600 text-white font-bold text-xs flex items-center justify-center">
                  {freelancerName.slice(0, 2).toUpperCase()}
                </div>
              )}
              <div>
                <p className="text-xs font-bold text-gray-900">{freelancerName}</p>
                <p className="text-[11px] text-gray-500">Freelancer</p>
              </div>
            </div>

            <div className="h-8 w-px bg-gray-200" />

            <button
              onClick={() => navigate(`/client/messages?freelancer=${freelancer.id}`)}
              className="p-2.5 bg-white hover:bg-indigo-50 text-gray-700 hover:text-indigo-600 rounded-xl border border-gray-200 transition-colors flex items-center gap-1.5 text-xs font-bold"
              title="Message Freelancer"
            >
              <MessageSquare className="w-4 h-4 text-indigo-600" />
              <span>Message</span>
            </button>
          </div>
        </div>

        {/* Contract Key Terms Grid */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          <div className="bg-indigo-50/60 rounded-2xl p-4 border border-indigo-100">
            <p className="text-[11px] font-bold text-indigo-600 uppercase tracking-wider">Total Contract Budget</p>
            <p className="text-2xl font-black text-indigo-900 mt-1">{formatCurrency(totalBudget)}</p>
          </div>

          <div className="bg-gray-50 rounded-2xl p-4 border border-gray-100">
            <p className="text-[11px] font-bold text-gray-400 uppercase tracking-wider">Contract Type</p>
            <p className="text-base font-bold text-gray-900 mt-1">Milestone-wise</p>
          </div>

          <div className="bg-gray-50 rounded-2xl p-4 border border-gray-100">
            <p className="text-[11px] font-bold text-gray-400 uppercase tracking-wider">Total Milestones</p>
            <p className="text-base font-bold text-gray-900 mt-1">{milestones.length} Stages</p>
          </div>

          <div className="bg-emerald-50/60 rounded-2xl p-4 border border-emerald-100">
            <p className="text-[11px] font-bold text-emerald-600 uppercase tracking-wider">Released to Freelancer</p>
            <p className="text-xl font-black text-emerald-800 mt-1">{formatCurrency(releasedAmount)}</p>
          </div>
        </div>

        {/* ── Payment Progress Bar ──────────────────────────────────────── */}
        <div className="bg-gray-50 rounded-2xl p-5 border border-gray-100 space-y-3">
          <div className="flex flex-wrap items-center justify-between text-xs gap-2">
            <span className="font-bold text-gray-800 flex items-center gap-1.5">
              <IndianRupee className="w-4 h-4 text-emerald-600" />
              Payment Release Progress: {formatCurrency(releasedAmount)} / {formatCurrency(totalBudget)} released
            </span>
            <span className="font-black text-indigo-600">{progressPercent}% Completed</span>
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
              <span className="w-2.5 h-2.5 rounded-full bg-gray-300" /> Pending Funding ({formatCurrency(pendingFundingAmount)})
            </span>
          </div>
        </div>
      </div>

      {/* ── Milestones Section ───────────────────────────────────────────── */}
      <div className="bg-white rounded-3xl p-8 border border-gray-200/80 shadow-sm space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <h2 className="text-xl font-black text-gray-900 tracking-tight">Milestones & Escrow Stages</h2>
            <p className="text-xs text-gray-500 mt-0.5">
              Each milestone is funded into escrow before work begins. Payments are released upon your approval of delivered work.
            </p>
          </div>

          <button
            onClick={() => setShowMilestoneModal(true)}
            className="px-4 py-2.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl text-xs font-bold transition-all shadow-sm flex items-center gap-2 self-start sm:self-auto"
          >
            <Plus className="w-4 h-4" /> Setup / Add Milestones
          </button>
        </div>

        {/* Milestone List Table */}
        {milestones.length === 0 ? (
          <div className="text-center py-12 bg-gray-50 rounded-2xl border border-dashed border-gray-200 space-y-4">
            <div className="w-12 h-12 bg-indigo-100 rounded-2xl flex items-center justify-center text-indigo-600 mx-auto">
              <Sparkles className="w-6 h-6" />
            </div>
            <div>
              <h3 className="text-base font-bold text-gray-900">Milestone Setup Pending</h3>
              <p className="text-xs text-gray-500 max-w-md mx-auto mt-1 font-semibold">
                Please configure the milestone schedule to send the proposal to the freelancer.
              </p>
            </div>
            <button
              onClick={() => setShowMilestoneModal(true)}
              className="px-5 py-2.5 bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-bold rounded-xl transition-all shadow-sm inline-flex items-center gap-2"
            >
              <Plus className="w-4 h-4" /> Setup Milestone Schedule
            </button>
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

                  // Check if there is an associated deliverable for this specific milestone
                  const linkMatch = m.deliverable_description ? m.deliverable_description.match(/https?:\/\/[^\s|]+/)?.[0] : null
                  const matchingDeliverable = deliverables.find(d => d.milestone_id === m.id && d.pdf_url)
                  const milestoneWorkPdf = linkMatch || matchingDeliverable?.pdf_url || (isSubmitted ? (deliverables.find(d => d.pdf_url)?.pdf_url || reports.find(r => r.pdf_url)?.pdf_url) : null)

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
                        {!isPaid && !isSubmitted && m.client_feedback && (
                          <div className="mt-2 p-2 bg-amber-50 rounded-xl text-xs text-amber-900 border border-amber-200 flex items-center gap-1.5">
                            <AlertTriangle className="w-3.5 h-3.5 text-amber-600 flex-shrink-0" />
                            <span className="font-semibold">Revision Requested: {m.client_feedback}</span>
                          </div>
                        )}
                      </td>

                      <td className="py-4 px-4 font-black text-gray-900 whitespace-nowrap">
                        {formatCurrency(m.amount)}
                        <span className="block text-[10px] text-gray-400 font-normal">
                          {m.percentage ? `${m.percentage}% of total` : ''}
                        </span>
                      </td>

                      <td className="py-4 px-4 text-xs font-semibold text-gray-600 whitespace-nowrap">
                        {m.due_date ? formatDate(m.due_date) : 'Flexible'}
                      </td>

                      <td className="py-4 px-4 whitespace-nowrap">
                        {isPaid && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
                            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" /> Released
                          </span>
                        )}
                        {isSubmitted && (
                          <div className="flex flex-col items-start gap-1.5">
                            <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-amber-50 text-amber-800 border border-amber-200">
                              <Clock className="w-3.5 h-3.5 text-amber-600" /> Worklog Submitted
                            </span>
                            {milestoneWorkPdf && (
                              <button
                                type="button"
                                onClick={() => {
                                  if (setPdfReadyUrl) {
                                    setPdfReadyUrl({
                                      url: milestoneWorkPdf,
                                      title: `${m.title} - Worklog Document`,
                                      body: 'Click download to view the verified worklog PDF.'
                                    })
                                  } else {
                                    window.open(milestoneWorkPdf, '_blank')
                                  }
                                }}
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-bold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 border border-emerald-200 transition-colors"
                              >
                                <Download className="w-3 h-3 text-emerald-600" /> Download PDF
                              </button>
                            )}
                          </div>
                        )}
                        {isFunded && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-indigo-50 text-indigo-700 border border-indigo-200">
                            <Lock className="w-3.5 h-3.5 text-indigo-600" /> Funded in Escrow
                          </span>
                        )}
                        {isOverdue && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-rose-50 text-rose-700 border border-rose-200">
                            <AlertTriangle className="w-3.5 h-3.5 text-rose-600" /> Overdue (No Submission)
                          </span>
                        )}
                        {isRefunded && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-slate-100 text-slate-600 border border-slate-200">
                            Refunded to Wallet
                          </span>
                        )}
                        {isPending && (
                          <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-gray-100 text-gray-600 border border-gray-200">
                            Pending Escrow Deposit
                          </span>
                        )}
                      </td>

                      <td className="py-4 px-4 text-right whitespace-nowrap">
                        {isPending && (
                          <button
                            onClick={() => triggerFundMilestone(m)}
                            disabled={actionLoading}
                            className="px-4 py-2 bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-bold rounded-xl shadow-sm transition-all flex items-center gap-1.5 ml-auto"
                          >
                            <CreditCard className="w-3.5 h-3.5" /> Fund Escrow
                          </button>
                        )}

                        {isSubmitted && (
                          <div className="flex items-center justify-end gap-2.5">
                            <button
                              onClick={() => {
                                setSelectedMilestone(m)
                                setShowReviewModal(true)
                              }}
                              className="w-24 h-9 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold rounded-xl shadow-xs transition-all flex items-center justify-center gap-1.5"
                            >
                              <Check className="w-3.5 h-3.5 stroke-[2.5]" /> Approve
                            </button>
                            <button
                              onClick={() => {
                                setSelectedMilestone(m)
                                setShowReviewModal(true)
                              }}
                              className="w-24 h-9 bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 text-xs font-bold rounded-xl transition-all flex items-center justify-center gap-1.5"
                            >
                              <X className="w-3.5 h-3.5 stroke-[2.5]" /> Reject
                            </button>
                          </div>
                        )}

                        {isFunded && (
                          <span className="text-xs font-semibold text-gray-400 italic">
                            Work In Progress
                          </span>
                        )}

                        {isOverdue && m.can_claim_refund && contract?.status === 'ACTIVE' && (
                          <button
                            type="button"
                            disabled={actionLoading}
                            onClick={() => {
                              setMilestoneToRefund(m)
                              setRefundReason('')
                              setShowRefundModal(true)
                            }}
                            className="px-3.5 py-2 bg-rose-600 hover:bg-rose-700 text-white text-xs font-bold rounded-xl shadow-sm transition-all flex items-center gap-1.5 ml-auto disabled:opacity-50"
                          >
                            <AlertTriangle className="w-3.5 h-3.5" /> Claim Escrow Refund
                          </button>
                        )}

                        {isRefunded && (
                          <span className="text-xs font-semibold text-slate-400 italic">
                            Escrow Refunded
                          </span>
                        )}

                        {isPaid && (
                          <button
                            onClick={() => {
                              const txPaymentId = m.payment_record_id || m.payment_id
                              if (txPaymentId) {
                                paymentsAPI.generateReceipt(txPaymentId, 'payment').then(res => {
                                  const url = res.data?.receipt_url || res.data?.pdf_url
                                  if (url && setPdfReadyUrl) {
                                    setPdfReadyUrl({ url, title: 'Payment Receipt Ready', body: 'Your milestone receipt is ready.' })
                                  } else if (url) {
                                    window.open(url, '_blank', 'noopener,noreferrer')
                                  } else {
                                    toast.info(res.data?.message || 'Generating receipt, please check notifications shortly.')
                                  }
                                }).catch(() => {
                                  handleDownloadReceipt(m)
                                })
                              } else {
                                handleDownloadReceipt(m)
                              }
                            }}
                            className="px-3 py-1.5 text-gray-600 hover:text-indigo-600 hover:bg-indigo-50 border border-gray-200 rounded-xl text-xs font-bold transition-all flex items-center gap-1.5 ml-auto"
                          >
                            <Download className="w-3.5 h-3.5" /> Receipt
                          </button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Section removed per user request */}

      {/* ── Milestone Setup Modal (Equal Distribution / Custom) ───────────── */}
      {showMilestoneModal && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4 overflow-y-auto">
          <div className="bg-white rounded-[2rem] w-full max-w-3xl p-8 shadow-[0_20px_50px_-12px_rgba(0,0,0,0.25)] space-y-8 relative animate-in fade-in zoom-in-95 duration-200 my-8 max-h-[90vh] overflow-y-auto">
            <button
              onClick={() => setShowMilestoneModal(false)}
              className="absolute top-6 right-6 text-gray-400 hover:text-gray-900 bg-gray-50 hover:bg-gray-100 p-2 rounded-full transition-colors"
            >
              <X className="w-5 h-5" />
            </button>

            <div>
              <h3 className="text-2xl font-black text-gray-900 tracking-tight">Configure Milestone Schedule</h3>
              <p className="text-sm text-gray-500 mt-1">
                Total Contract Budget: <span className="font-black text-indigo-600">{formatCurrency(totalBudget)}</span>
              </p>
            </div>

            {/* Tabs */}
            <div className="flex bg-gray-100/80 p-1.5 rounded-2xl shadow-inner">
              <button
                type="button"
                onClick={() => setActiveSetupTab('auto')}
                className={`flex-1 py-3 text-sm font-bold rounded-xl transition-all duration-200 ${
                  activeSetupTab === 'auto' ? 'bg-white text-indigo-700 shadow-sm' : 'text-gray-500 hover:text-gray-700 hover:bg-gray-200/50'
                }`}
              >
                Auto-Generator
              </button>
              <button
                type="button"
                onClick={() => setActiveSetupTab('manual')}
                className={`flex-1 py-3 text-sm font-bold rounded-xl transition-all duration-200 ${
                  activeSetupTab === 'manual' ? 'bg-white text-indigo-700 shadow-sm' : 'text-gray-500 hover:text-gray-700 hover:bg-gray-200/50'
                }`}
              >
                Custom Setup
              </button>
            </div>

            {/* Mode 1: Equal Distribution */}
            {activeSetupTab === 'auto' && (
              <div className="space-y-4">
                <div className="p-4 bg-indigo-50/70 rounded-2xl border border-indigo-100 space-y-3">
                  <div className="flex items-center gap-2">
                    <Sparkles className="w-4 h-4 text-indigo-600" />
                    <h4 className="text-sm font-bold text-indigo-900">Equal Distribution Generator</h4>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-xs font-bold text-gray-700 mb-2">Number of Milestones</label>
                      <select
                        value={milestoneCount}
                        onChange={(e) => setMilestoneCount(e.target.value)}
                        className="w-full p-3.5 text-sm bg-white border border-gray-200 rounded-xl focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold transition-all shadow-sm"
                      >
                        <option value="2">2 Milestones (50% each)</option>
                        <option value="3">3 Milestones (33.3% each)</option>
                        <option value="4">4 Milestones (25% each)</option>
                        <option value="6">6 Milestones (16.6% each)</option>
                      </select>
                    </div>

                    <div>
                      <label className="block text-xs font-bold text-gray-700 mb-2">Frequency Interval</label>
                      <select
                        value={milestoneInterval}
                        onChange={(e) => setMilestoneInterval(e.target.value)}
                        className="w-full p-3.5 text-sm bg-white border border-gray-200 rounded-xl focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold transition-all shadow-sm"
                      >
                        <option value="monthly">Monthly Milestones</option>
                        <option value="biweekly">Bi-weekly (14 days)</option>
                        <option value="custom">Custom Spacing</option>
                      </select>
                    </div>
                  </div>
                </div>

                {/* Milestone Detail Form Blocks */}
                <div className="space-y-4 max-h-[500px] overflow-y-auto pr-2 custom-scrollbar">
                  {generatedMilestones.map((m, idx) => (
                    <div key={idx} className="p-5 bg-white border border-gray-200 shadow-sm rounded-2xl space-y-4 hover:shadow-md transition-shadow">
                      <div className="flex justify-between items-center text-sm font-black text-gray-900 border-b border-gray-100 pb-3">
                        <span className="flex items-center gap-2">
                          <span className="bg-indigo-100 text-indigo-700 px-2 py-0.5 rounded text-xs">#{idx + 1}</span> 
                          Stage Details
                        </span>
                        <span className="text-indigo-600 bg-indigo-50 px-3 py-1 rounded-full">{formatCurrency(m.amount)}</span>
                      </div>
                      <div className="grid grid-cols-2 gap-4">
                        <div>
                          <label className="block text-xs font-bold text-gray-600 mb-2">Title</label>
                          <input
                            type="text"
                            required
                            value={m.title}
                            onChange={(e) => {
                              const newList = [...generatedMilestones]
                              newList[idx].title = e.target.value
                              setGeneratedMilestones(newList)
                            }}
                            className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold text-gray-900 transition-all"
                          />
                        </div>
                        <div>
                          <label className="block text-xs font-bold text-gray-600 mb-2">Due Date</label>
                          <input
                            type="date"
                            value={m.due_date}
                            onChange={(e) => {
                              const newList = [...generatedMilestones]
                              newList[idx].due_date = e.target.value
                              setGeneratedMilestones(newList)
                            }}
                            className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold text-gray-900 transition-all"
                          />
                        </div>
                      </div>
                      <div>
                        <label className="block text-xs font-bold text-gray-600 mb-2">Description</label>
                        <textarea
                          rows={2}
                          required
                          value={m.description}
                          onChange={(e) => {
                            const newList = [...generatedMilestones]
                            newList[idx].description = e.target.value
                            setGeneratedMilestones(newList)
                          }}
                          placeholder="Provide details about the deliverables of this stage..."
                          className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold text-gray-800 transition-all"
                        />
                      </div>
                    </div>
                  ))}
                </div>

                <button
                  type="button"
                  onClick={() => handleProposeSchedule(generatedMilestones)}
                  disabled={actionLoading}
                  className="w-full py-4 mt-6 bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 text-white rounded-2xl text-sm font-black tracking-wide transition-all shadow-md hover:shadow-xl hover:-translate-y-0.5"
                >
                  {actionLoading ? 'Proposing Milestones...' : 'Propose Milestone Schedule'}
                </button>
              </div>
            )}

            {/* Mode 2: Custom Milestone Form */}
            {activeSetupTab === 'manual' && (
              <div className="space-y-4">
                <form onSubmit={handleAddLocalCustomMilestone} className="space-y-4 p-5 bg-white border border-gray-200 shadow-sm rounded-2xl hover:shadow-md transition-shadow">
                  <div>
                    <label className="block text-xs font-bold text-gray-600 mb-2">Milestone Title</label>
                    <input
                      type="text"
                      required
                      value={customMilestone.title}
                      onChange={(e) => setCustomMilestone({ ...customMilestone, title: e.target.value })}
                      placeholder="e.g. Design Wireframes & Architecture"
                      className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold transition-all"
                    />
                  </div>

                  <div>
                    <label className="block text-xs font-bold text-gray-600 mb-2">Milestone Description</label>
                    <textarea
                      rows={2}
                      required
                      value={customMilestone.description}
                      onChange={(e) => setCustomMilestone({ ...customMilestone, description: e.target.value })}
                      placeholder="Provide details about the deliverables of this stage..."
                      className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold transition-all"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <label className="block text-xs font-bold text-gray-600 mb-2">Amount ($)</label>
                      <input
                        type="number"
                        required
                        min="1"
                        value={customMilestone.amount}
                        onChange={(e) => setCustomMilestone({ ...customMilestone, amount: e.target.value })}
                        placeholder="e.g. 500"
                        className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold transition-all"
                      />
                    </div>

                    <div>
                      <label className="block text-xs font-bold text-gray-600 mb-2">Due Date</label>
                      <input
                        type="date"
                        value={customMilestone.due_date}
                        onChange={(e) => setCustomMilestone({ ...customMilestone, due_date: e.target.value })}
                        className="w-full p-3 text-sm bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:border-indigo-400 focus:ring-4 focus:ring-indigo-100 font-semibold transition-all"
                      />
                    </div>
                  </div>

                  <button
                    type="submit"
                    className="w-full py-3 bg-gray-900 hover:bg-black text-white rounded-xl text-sm font-bold transition-all shadow-sm flex items-center justify-center gap-2 mt-2"
                  >
                    <Plus className="w-4 h-4" /> Add Custom Milestone
                  </button>
                </form>

                {/* Added custom milestones list */}
                {customMilestonesList.length > 0 && (
                  <div className="space-y-4 pt-4 border-t border-gray-200 mt-6">
                    <div className="flex justify-between items-center text-sm font-black text-gray-900 px-1">
                      <span>Proposed Milestone List</span>
                      <span className="bg-gray-100 py-1.5 px-3 rounded-full text-xs">
                        Allocated:{' '}
                        <span className="text-indigo-600">
                          {formatCurrency(customMilestonesList.reduce((sum, m) => sum + parseFloat(m.amount || 0), 0))}
                        </span>{' '}
                        / {formatCurrency(totalBudget)}
                      </span>
                    </div>

                    <div className="space-y-3 max-h-60 overflow-y-auto pr-2 custom-scrollbar">
                      {customMilestonesList.map((m, idx) => (
                        <div key={idx} className="flex justify-between items-center p-4 bg-gray-50 border border-gray-200 shadow-sm rounded-2xl text-sm transition-all hover:bg-white">
                          <div className="flex gap-3 items-center">
                            <span className="bg-white border border-gray-200 w-8 h-8 rounded-full flex items-center justify-center font-bold text-xs text-gray-500">
                              {idx + 1}
                            </span>
                            <div>
                              <p className="font-bold text-gray-900">{m.title}</p>
                              <p className="text-xs text-gray-500 font-medium mt-0.5 truncate max-w-[280px]">{m.description}</p>
                            </div>
                          </div>
                          <div className="flex items-center gap-4 text-right flex-shrink-0">
                            <div>
                              <p className="font-black text-indigo-700 bg-indigo-50 px-2 py-0.5 rounded">{formatCurrency(m.amount)}</p>
                              <p className="text-[10px] text-gray-400 mt-1 font-bold uppercase">{m.due_date || 'No due date'}</p>
                            </div>
                            <button
                              type="button"
                              onClick={() => handleRemoveLocalCustomMilestone(idx)}
                              className="p-1.5 text-red-500 hover:text-white hover:bg-red-500 rounded-lg transition-colors border border-transparent hover:border-red-600 shadow-sm"
                            >
                              <X className="w-4 h-4" />
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>

                    <button
                      type="button"
                      onClick={() => handleProposeSchedule(customMilestonesList)}
                      disabled={
                        actionLoading ||
                        Math.abs(
                          customMilestonesList.reduce((sum, m) => sum + parseFloat(m.amount || 0), 0) - totalBudget
                        ) > 0.01
                      }
                      className="w-full py-4 mt-2 bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 disabled:opacity-40 disabled:hover:from-indigo-600 disabled:hover:to-violet-600 text-white rounded-2xl text-sm font-black tracking-wide transition-all shadow-md hover:shadow-xl hover:-translate-y-0.5"
                    >
                      {actionLoading ? 'Proposing Milestones...' : 'Propose Milestone Schedule'}
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ── Review Deliverable Modal ────────────────────────────────────── */}
      {showReviewModal && selectedMilestone && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-3xl w-full max-w-lg p-6 shadow-2xl space-y-6 relative animate-in fade-in zoom-in-95 duration-150">
            <button
              onClick={() => {
                setShowReviewModal(false)
                setRevisionFeedback('')
              }}
              className="absolute top-5 right-5 text-gray-400 hover:text-gray-600 p-1 rounded-lg"
            >
              <X className="w-5 h-5" />
            </button>

            <div>
              <h3 className="text-lg font-bold text-gray-900">Review Milestone Deliverable</h3>
              <p className="text-xs text-gray-500 mt-0.5">{selectedMilestone.title}</p>
            </div>

            <div className="p-4 bg-gray-50 rounded-2xl border border-gray-100 space-y-3">
              <div className="flex justify-between items-center text-xs">
                <span className="font-bold text-gray-500">Escrow Payment:</span>
                <span className="font-black text-gray-900 text-sm">{formatCurrency(selectedMilestone.amount)}</span>
              </div>
              {selectedMilestone.description && (
                <p className="text-xs text-gray-600">{selectedMilestone.description}</p>
              )}
              {selectedMilestone.deliverable_description && (() => {
                const parts = selectedMilestone.deliverable_description.split(' | Link: ');
                const description = parts[0];
                const link = parts[1];
                return (
                  <div className="pt-2 space-y-2 border-t border-gray-200/60">
                    <div>
                      <p className="text-xs font-bold text-gray-800">Submitted Deliverable Notes:</p>
                      <p className="text-xs text-gray-600 mt-0.5 bg-white p-3 rounded-xl border border-gray-200">{description}</p>
                    </div>
                    {link && (
                      <div className="pt-1">
                        <button
                          type="button"
                          onClick={() => {
                            if (setPdfReadyUrl) {
                              setPdfReadyUrl({
                                url: link,
                                title: `${selectedMilestone.title} - Verified PDF`,
                                body: 'Click download to view the official verified worklog document.'
                              })
                            } else {
                              window.open(link, '_blank')
                            }
                          }}
                          className="inline-flex items-center gap-1.5 text-xs font-bold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 px-3.5 py-2 rounded-xl border border-emerald-200 transition-all shadow-2xs"
                        >
                          <Download className="w-3.5 h-3.5" /> Download Submitted Worklog PDF
                        </button>
                      </div>
                    )}
                  </div>
                );
              })()}
            </div>

            <div>
              <label className="block text-xs font-bold text-gray-700 mb-1">
                Rejection Reason / Revision Instructions <span className="font-normal text-gray-400">(Required if rejecting)</span>
              </label>
              <textarea
                rows={3}
                value={revisionFeedback}
                onChange={(e) => setRevisionFeedback(e.target.value)}
                placeholder="Explain what needs to be changed or why the worklog is being rejected..."
                className="w-full p-3 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </div>

            <div className="flex items-center gap-3">
              <button
                onClick={() => handleApproveMilestone(selectedMilestone.id)}
                disabled={actionLoading}
                className="flex-1 py-2.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-xl text-xs font-bold transition-all shadow-sm flex items-center justify-center gap-1.5"
              >
                <Check className="w-4 h-4" /> Approve & Release {formatCurrency(selectedMilestone.amount)}
              </button>

              <button
                onClick={() => handleRejectMilestone(selectedMilestone.id)}
                disabled={actionLoading}
                className="px-4 py-2.5 bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 rounded-xl text-xs font-bold transition-all flex items-center gap-1"
              >
                <X className="w-4 h-4" /> Reject Worklog
              </button>
            </div>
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
                  className="w-full p-2.5 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500 font-semibold"
                >
                  <option value="QUALITY_ISSUE">Work quality does not match agreement</option>
                  <option value="NON_DELIVERY">Freelancer missed deadline / unresponsive</option>
                  <option value="SCOPE_DISPUTE">Scope disagreement on deliverable</option>
                  <option value="OTHER">Other grievance</option>
                </select>
              </div>

              <div>
                <label className="block text-xs font-bold text-gray-700 mb-1">Details & Evidence</label>
                <textarea
                  rows={4}
                  required
                  value={disputeForm.description}
                  onChange={(e) => setDisputeForm({ ...disputeForm, description: e.target.value })}
                  placeholder="Explain the reason for the dispute and steps taken so far..."
                  className="w-full p-3 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
                />
              </div>

              <div className="p-3 bg-amber-50 rounded-xl text-[11px] text-amber-800 border border-amber-200">
                Funds currently in escrow will remain locked during the mediation process.
              </div>

              <button
                type="submit"
                disabled={actionLoading}
                className="w-full py-2.5 bg-amber-600 hover:bg-amber-700 text-white rounded-xl text-xs font-bold transition-all shadow-sm"
              >
                {actionLoading ? 'Submitting Dispute...' : 'Submit Dispute to Support'}
              </button>
            </form>
          </div>
        </div>
      )}

      {/* ── Terminate Contract Modal ────────────────────────────────────── */}
      {showTerminateModal && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-3xl w-full max-w-md p-6 shadow-2xl space-y-5 relative animate-in fade-in zoom-in-95 duration-150">
            <button
              onClick={() => setShowTerminateModal(false)}
              className="absolute top-5 right-5 text-gray-400 hover:text-gray-600 p-1 rounded-lg"
            >
              <X className="w-5 h-5" />
            </button>

            <div className="flex items-center gap-3">
              <div className="w-10 h-10 bg-red-50 rounded-xl flex items-center justify-center text-red-600">
                <AlertCircle className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-lg font-bold text-gray-900">Terminate Contract</h3>
                <p className="text-xs text-gray-500">Contract #{contract.id}</p>
              </div>
            </div>

            <div className="p-3.5 bg-red-50 rounded-xl border border-red-200 text-xs text-red-800 space-y-1">
              <p className="font-bold">Important Notice:</p>
              <p>
                Terminating this contract will cancel pending milestones. Unreleased escrow funds will be subject to mutual agreement or dispute resolution.
              </p>
            </div>

            <form onSubmit={handleTerminateContract} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-gray-700 mb-1">Reason for Termination</label>
                <textarea
                  rows={3}
                  required
                  value={terminateExplanation}
                  onChange={(e) => setTerminateExplanation(e.target.value)}
                  placeholder="Provide an explanation for cancelling this contract..."
                  className="w-full p-3 text-xs bg-gray-50 border border-gray-200 rounded-xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-red-500"
                />
              </div>

              <button
                type="submit"
                disabled={actionLoading}
                className="w-full py-2.5 bg-red-600 hover:bg-red-700 text-white rounded-xl text-xs font-bold transition-all shadow-sm"
              >
                {actionLoading ? 'Terminating...' : 'Confirm Contract Termination'}
              </button>
            </form>
          </div>
        </div>
      )}
      {/* Payment Choice / Wallet Modal */}
      {showPaymentChoiceModal && milestoneToFund && (
        <div className="fixed inset-0 bg-black/50 z-50 flex items-center justify-center p-4">
          <div className="bg-white w-full max-w-md rounded-3xl p-6 shadow-2xl relative animate-in fade-in zoom-in-95 duration-200">
            <button
              onClick={() => setShowPaymentChoiceModal(false)}
              className="absolute top-4 right-4 p-1 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100"
            >
              <X className="w-5 h-5" />
            </button>

            <h3 className="text-base font-extrabold text-gray-900 mb-2 flex items-center gap-2">
              <CreditCard className="w-5 h-5 text-indigo-600" /> Secure Escrow Deposit
            </h3>
            <p className="text-xs text-gray-500 mb-4 font-semibold">
              Select your payment method to fund the milestone: <span className="text-gray-900 font-bold">"{milestoneToFund.title}"</span>.
            </p>

            <div className="p-4 bg-gray-50 border border-gray-150 rounded-2xl mb-6 space-y-2">
              <div className="flex justify-between text-xs font-bold">
                <span className="text-gray-500">Milestone Amount:</span>
                <span className="text-gray-900">{formatCurrency(milestoneToFund.amount)}</span>
              </div>
              <div className="flex justify-between text-xs font-bold">
                <span className="text-gray-500">Your Wallet Balance:</span>
                <span className="text-gray-900">{formatCurrency(walletBalance)}</span>
              </div>
            </div>

            <div className="space-y-3">
              {walletBalance >= parseFloat(milestoneToFund.amount) ? (
                /* Pay from Wallet Option */
                <button
                  onClick={handleFundMilestoneFromWallet}
                  disabled={actionLoading}
                  className="w-full bg-indigo-600 hover:bg-indigo-700 text-white font-bold py-3 px-4 rounded-xl text-xs transition-colors flex items-center justify-center gap-2 shadow-sm"
                >
                  <Wallet className="w-4 h-4" /> Pay from Wallet Balance (Instant)
                </button>
              ) : (
                /* Top-up & Pay Option */
                <button
                  onClick={() => handleFundMilestoneTopUp(parseFloat(milestoneToFund.amount) - walletBalance)}
                  disabled={actionLoading}
                  className="w-full bg-indigo-600 hover:bg-indigo-700 text-white font-bold py-3 px-4 rounded-xl text-xs transition-colors flex items-center justify-center gap-2 shadow-sm"
                >
                  <Plus className="w-4 h-4" /> Top-up & Pay ({formatCurrency(parseFloat(milestoneToFund.amount) - walletBalance)} difference)
                </button>
              )}

              {/* Direct Gateway Pay Option */}
              <button
                onClick={() => {
                  setShowPaymentChoiceModal(false)
                  handleFundMilestoneDirect(milestoneToFund)
                }}
                disabled={actionLoading}
                className="w-full bg-gray-50 hover:bg-gray-100 border border-gray-200 text-gray-700 font-bold py-3 px-4 rounded-xl text-xs transition-colors flex items-center justify-center gap-2"
              >
                <CreditCard className="w-4 h-4" /> Pay via Direct Gateway Checkout
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Mandatory 5-Star Contract Review Pop-up ────────────────────────────── */}
      {showMandatoryRatingModal && (
        <div className="fixed inset-0 z-[9999] bg-black/75 backdrop-blur-md flex items-center justify-center p-4 animate-in fade-in duration-200">
          <div className="bg-white rounded-3xl p-8 max-w-md w-full shadow-2xl border border-gray-100 text-center space-y-6 relative animate-in zoom-in-95 duration-200">
            {/* Top Star Glow Badge */}
            <div className="w-16 h-16 mx-auto rounded-2xl bg-amber-50 border border-amber-200 text-amber-500 flex items-center justify-center shadow-lg shadow-amber-500/10">
              <Star className="w-9 h-9 fill-amber-400 stroke-amber-500" />
            </div>

            {/* Header Text */}
            <div className="space-y-1.5">
              <span className="text-[11px] font-black uppercase tracking-wider text-emerald-600 bg-emerald-50 border border-emerald-200 px-3 py-1 rounded-full">
                Contract 100% Completed
              </span>
              <h3 className="text-xl font-extrabold text-gray-900 pt-1">
                Rate Your Experience
              </h3>
              <p className="text-xs text-gray-500 leading-relaxed max-w-sm mx-auto">
                All milestones for <strong className="text-gray-800">{contract?.bid?.project?.title || contract?.project?.title || 'this project'}</strong> have been released. Please rate the freelancer <strong className="text-gray-800">{contract?.bid?.freelancer?.full_name || contract?.freelancer?.full_name || contract?.bid?.freelancer?.email || 'Freelancer'}</strong>.
              </p>
            </div>

            {/* Interactive 5 Big Gold Stars */}
            <div className="py-2">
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

              {/* Dynamic Star Rating Label */}
              <p className="text-xs font-bold text-amber-600 mt-2.5">
                {selectedRating === 5 && '★★★★★ 5 Stars — Exceptional Performance!'}
                {selectedRating === 4 && '★★★★☆ 4 Stars — Very Good Work'}
                {selectedRating === 3 && '★★★☆☆ 3 Stars — Good / Satisfactory'}
                {selectedRating === 2 && '★★☆☆☆ 2 Stars — Needs Improvement'}
                {selectedRating === 1 && '★☆☆☆☆ 1 Star — Unsatisfactory'}
              </p>
            </div>

            {/* Submit Action */}
            <div className="pt-2">
              <button
                type="button"
                disabled={submittingRating || selectedRating < 1}
                onClick={handleSubmitRating}
                className="w-full py-3.5 px-6 rounded-2xl bg-amber-500 hover:bg-amber-600 active:bg-amber-700 text-white font-bold text-sm shadow-lg shadow-amber-500/25 transition-all flex items-center justify-center gap-2 disabled:opacity-50 cursor-pointer"
              >
                {submittingRating ? (
                  <>
                    <RefreshCw className="w-4 h-4 animate-spin" />
                    Submitting Rating...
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

      {/* ── Overdue Escrow Refund Confirmation Modal ─────────────────────── */}
      {showRefundModal && milestoneToRefund && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-3xl w-full max-w-md p-6 shadow-2xl space-y-5 relative animate-in fade-in zoom-in-95 duration-200">
            <button
              type="button"
              onClick={() => {
                setShowRefundModal(false)
                setMilestoneToRefund(null)
              }}
              className="absolute top-5 right-5 text-gray-400 hover:text-gray-800 p-1.5 rounded-full hover:bg-gray-100"
            >
              <X className="w-4 h-4" />
            </button>

            <div className="flex items-start gap-3">
              <div className="p-2.5 rounded-2xl bg-rose-50 text-rose-600">
                <AlertTriangle className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-lg font-extrabold text-gray-900">Claim Escrow Refund</h3>
                <p className="text-xs text-gray-500 mt-0.5">
                  Milestone "{milestoneToRefund.title}" is overdue past its grace period with no submission.
                </p>
              </div>
            </div>

            <div className="p-4 rounded-2xl bg-rose-50 border border-rose-200 text-xs text-rose-900 space-y-1.5">
              <p><strong>Refund to Client Wallet:</strong> {formatCurrency(totalRefundableEscrow)} (all remaining escrowed milestones)</p>
              <p><strong>Contract effect:</strong> Contract will be marked <strong>TERMINATED</strong>. Previously paid milestones stay paid.</p>
            </div>

            <form onSubmit={handleConfirmOverdueRefund} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-gray-700 mb-1.5">
                  Reason (optional)
                </label>
                <textarea
                  rows={3}
                  value={refundReason}
                  onChange={(e) => setRefundReason(e.target.value)}
                  placeholder="e.g., No response or deliverable after deadline grace period."
                  className="w-full px-3.5 py-2.5 text-sm border border-gray-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-rose-500"
                />
              </div>

              <div className="flex items-center justify-end gap-2.5 pt-1">
                <button
                  type="button"
                  onClick={() => {
                    setShowRefundModal(false)
                    setMilestoneToRefund(null)
                  }}
                  className="px-4 py-2 text-xs font-bold text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-xl"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={actionLoading}
                  className="px-4 py-2 text-xs font-bold text-white bg-rose-600 hover:bg-rose-700 rounded-xl disabled:opacity-50"
                >
                  {actionLoading ? 'Processing Refund...' : 'Confirm Refund & Terminate'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  )
}
