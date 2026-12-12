import { useState, useEffect, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { contractsAPI } from '../../api/bids'
import { Skeleton } from '../../components/common/Skeleton'
import { formatCurrency } from '../../utils/formatCurrency'
import {
  SparklesIcon,
  BriefcaseIcon,
  ClockIcon,
  CheckCircleIcon,
  ArrowRightIcon,
  MagnifyingGlassIcon,
  UserCircleIcon,
  ExclamationTriangleIcon,
  LockClosedIcon,
  ArrowDownTrayIcon,
  FunnelIcon,
} from '@heroicons/react/24/outline'

const isApproved = (m) => m?.status === 'APPROVED' || m?.status === 'PAID'
const isInProgress = (m) => m?.status === 'IN_PROGRESS'
const isSubmitted = (m) => m?.status === 'SUBMITTED'
const hasRevision = (m) => isInProgress(m) && Boolean(m?.client_feedback?.trim())

const extractPdfLink = (m) =>
  m?.deliverable_description?.includes('| Link:')
    ? m.deliverable_description.split('| Link:')[1]?.trim()
    : null

const milestoneStatusMeta = (m) => {
  if (hasRevision(m)) {
    return { label: 'Revision Requested', cls: 'bg-rose-50 text-rose-700 border-rose-200' }
  }
  switch (m?.status) {
    case 'APPROVED':
    case 'PAID':
      return { label: 'Released', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' }
    case 'SUBMITTED':
      return { label: 'Under Review', cls: 'bg-amber-50 text-amber-700 border-amber-200' }
    case 'IN_PROGRESS':
      return { label: 'Ready for Worklog', cls: 'bg-blue-50 text-blue-700 border-blue-200' }
    default:
      return { label: 'Awaiting Escrow', cls: 'bg-gray-100 text-gray-600 border-gray-200' }
  }
}

const FreelancerWorklogsPage = () => {
  const navigate = useNavigate()
  const [contracts, setContracts] = useState([])
  const [loading, setLoading] = useState(true)
  const [searchQuery, setSearchQuery] = useState('')
  const [milestoneCategory, setMilestoneCategory] = useState('ALL')
  const [selectedContractId, setSelectedContractId] = useState('ALL')

  useEffect(() => {
    fetchContracts()
  }, [])

  const fetchContracts = async () => {
    setLoading(true)
    try {
      const res = await contractsAPI.getContracts()
      const list = Array.isArray(res.data) ? res.data : (res.data.results || [])
      setContracts(list)
    } catch (err) {
      console.error('Error fetching contracts:', err)
    } finally {
      setLoading(false)
    }
  }

  // Flatten all milestones with parent contract info for isolated milestone selection & filtering
  const allMilestoneEntries = useMemo(() => {
    const entries = []
    contracts.forEach((contract) => {
      const projectTitle = contract.project?.title || contract.project_title || contract.title || 'Untitled Project'
      const clientName = contract.client?.first_name
        ? `${contract.client.first_name} ${contract.client.last_name || ''}`.trim()
        : (contract.client_name || contract.client?.email || 'Client')
      const milestones = Array.isArray(contract.milestones) ? contract.milestones : []

      milestones.forEach((m, idx) => {
        entries.push({
          contract,
          contractId: contract.id,
          projectTitle,
          clientName,
          clientAvatar: contract.client?.avatar || '',
          milestone: m,
          stepNumber: m.order || idx + 1,
          totalSteps: milestones.length,
        })
      })
    })
    return entries
  }, [contracts])

  const counts = useMemo(() => ({
    ALL: allMilestoneEntries.length,
    ACTION_NEEDED: allMilestoneEntries.filter((e) => isInProgress(e.milestone)).length,
    REVISION: allMilestoneEntries.filter((e) => hasRevision(e.milestone)).length,
    SUBMITTED: allMilestoneEntries.filter((e) => isSubmitted(e.milestone)).length,
    COMPLETED: allMilestoneEntries.filter((e) => isApproved(e.milestone)).length,
    PENDING: allMilestoneEntries.filter((e) => !isInProgress(e.milestone) && !isSubmitted(e.milestone) && !isApproved(e.milestone)).length,
  }), [allMilestoneEntries])

  const filteredContracts = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()

    return contracts
      .filter((c) => selectedContractId === 'ALL' || String(c.id) === String(selectedContractId))
      .map((contract) => {
        const projectTitle = (contract.project?.title || contract.project_title || contract.title || '').toLowerCase()
        const clientName = (
          contract.client?.first_name
            ? `${contract.client.first_name} ${contract.client.last_name || ''}`
            : (contract.client_name || contract.client?.email || '')
        ).toLowerCase()
        const contractMatchesSearch = !q || projectTitle.includes(q) || clientName.includes(q)

        const rawMilestones = Array.isArray(contract.milestones) ? contract.milestones : []
        const visibleMilestones = rawMilestones.filter((m) => {
          const matchesCategory =
            milestoneCategory === 'ALL' ||
            (milestoneCategory === 'ACTION_NEEDED' && isInProgress(m)) ||
            (milestoneCategory === 'REVISION' && hasRevision(m)) ||
            (milestoneCategory === 'SUBMITTED' && isSubmitted(m)) ||
            (milestoneCategory === 'COMPLETED' && isApproved(m)) ||
            (milestoneCategory === 'PENDING' && !isInProgress(m) && !isSubmitted(m) && !isApproved(m))

          const mText = `${m.title || ''} ${m.description || ''}`.toLowerCase()
          const matchesSearch = contractMatchesSearch || mText.includes(q)
          return matchesCategory && matchesSearch
        })

        return {
          contract,
          totalMilestones: rawMilestones.length,
          visibleMilestones,
          contractMatchesSearch,
        }
      })
      .filter((item) => {
        if (item.visibleMilestones.length > 0) return true
        // Show empty-milestone contract only in ALL view when search matches contract itself
        return milestoneCategory === 'ALL' && item.totalMilestones === 0 && item.contractMatchesSearch
      })
  }, [contracts, selectedContractId, milestoneCategory, searchQuery])

  return (
    <div className="max-w-7xl mx-auto space-y-7 pb-16">
      {/* ── Top Header ── */}
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <span className="p-2 rounded-xl bg-blue-50 text-blue-600 border border-blue-200">
              <SparklesIcon className="w-5 h-5" />
            </span>
            <h1 className="text-2xl sm:text-3xl font-extrabold text-gray-900 tracking-tight">
              AI Work Logs & Milestones
            </h1>
          </div>
          <p className="text-sm text-gray-500 mt-1 max-w-2xl">
            Filter by milestone status or project, select the exact milestone you are submitting, and generate your AI worklog report in one click.
          </p>
        </div>
      </div>

      {/* ── Key Metrics Cards ── */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-5">
        <button
          type="button"
          onClick={() => setMilestoneCategory('ACTION_NEEDED')}
          className="text-left bg-white rounded-2xl border border-gray-200 hover:border-blue-300 p-5 shadow-xs flex items-center gap-4 transition-all cursor-pointer"
        >
          <div className="p-3 bg-blue-50 rounded-xl text-blue-600 border border-blue-200">
            <SparklesIcon className="w-6 h-6" />
          </div>
          <div>
            <span className="text-[11px] font-bold text-gray-400 uppercase tracking-wider">Ready to Submit</span>
            <div className="flex items-center gap-2 mt-0.5">
              <span className="text-2xl font-black text-gray-900">{counts.ACTION_NEEDED}</span>
              {counts.REVISION > 0 && (
                <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 border border-rose-200">
                  {counts.REVISION} revision
                </span>
              )}
            </div>
            <span className="text-xs text-gray-500 font-medium">Funded milestones ready for AI report</span>
          </div>
        </button>

        <button
          type="button"
          onClick={() => setMilestoneCategory('SUBMITTED')}
          className="text-left bg-white rounded-2xl border border-gray-200 hover:border-amber-300 p-5 shadow-xs flex items-center gap-4 transition-all cursor-pointer"
        >
          <div className="p-3 bg-amber-50 rounded-xl text-amber-600 border border-amber-200">
            <ClockIcon className="w-6 h-6" />
          </div>
          <div>
            <span className="text-[11px] font-bold text-gray-400 uppercase tracking-wider">Under Client Review</span>
            <div className="text-2xl font-black text-gray-900 mt-0.5">{counts.SUBMITTED}</div>
            <span className="text-xs text-gray-500 font-medium">Submitted PDF reports awaiting approval</span>
          </div>
        </button>

        <button
          type="button"
          onClick={() => setMilestoneCategory('COMPLETED')}
          className="text-left bg-white rounded-2xl border border-gray-200 hover:border-emerald-300 p-5 shadow-xs flex items-center gap-4 transition-all cursor-pointer"
        >
          <div className="p-3 bg-emerald-50 rounded-xl text-emerald-600 border border-emerald-200">
            <CheckCircleIcon className="w-6 h-6" />
          </div>
          <div>
            <span className="text-[11px] font-bold text-gray-400 uppercase tracking-wider">Released Milestones</span>
            <div className="text-2xl font-black text-gray-900 mt-0.5">{counts.COMPLETED}</div>
            <span className="text-xs text-gray-500 font-medium">Completed milestones & archived PDFs</span>
          </div>
        </button>
      </div>

      {/* ── Separated Filter Controls: Category Tabs + Contract Dropdown + Search ── */}
      <div className="bg-white rounded-2xl border border-gray-200 p-4 shadow-2xs space-y-3">
        <div className="flex flex-col lg:flex-row items-stretch lg:items-center justify-between gap-3">
          {/* Search Input */}
          <div className="relative flex-1 min-w-0">
            <MagnifyingGlassIcon className="w-4 h-4 text-gray-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              placeholder="Search by milestone title, project, or client..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-full pl-10 pr-4 py-2.5 bg-gray-50 focus:bg-white border border-gray-200 rounded-xl text-xs font-medium text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 transition-all"
            />
          </div>

          {/* Project / Contract Filter Dropdown */}
          <div className="flex items-center gap-2 shrink-0">
            <FunnelIcon className="w-4 h-4 text-gray-400 shrink-0" />
            <select
              value={selectedContractId}
              onChange={(e) => setSelectedContractId(e.target.value)}
              className="bg-gray-50 border border-gray-200 rounded-xl px-3.5 py-2.5 text-xs font-bold text-gray-800 focus:outline-none focus:border-blue-500 min-w-[200px]"
            >
              <option value="ALL">All Projects ({contracts.length})</option>
              {contracts.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.project?.title || c.project_title || `Contract #${c.id}`}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Milestone Category Pills */}
        <div className="flex items-center gap-1.5 p-1 bg-gray-100 rounded-xl text-xs font-bold text-gray-600 overflow-x-auto">
          {[
            { key: 'ALL', label: 'All Milestones', count: counts.ALL },
            { key: 'ACTION_NEEDED', label: 'Ready to Submit', count: counts.ACTION_NEEDED },
            { key: 'REVISION', label: 'Revisions Needed', count: counts.REVISION },
            { key: 'SUBMITTED', label: 'Under Review', count: counts.SUBMITTED },
            { key: 'COMPLETED', label: 'Released', count: counts.COMPLETED },
            { key: 'PENDING', label: 'Awaiting Escrow', count: counts.PENDING },
          ].map((tab) => (
            <button
              key={tab.key}
              type="button"
              onClick={() => setMilestoneCategory(tab.key)}
              className={`px-3.5 py-1.5 rounded-lg transition-all flex items-center gap-1.5 whitespace-nowrap cursor-pointer ${
                milestoneCategory === tab.key
                  ? 'bg-white text-gray-900 shadow-xs'
                  : 'hover:text-gray-900'
              }`}
            >
              {tab.label}
              <span
                className={`text-[10px] px-1.5 py-0.2 rounded-full font-bold ${
                  milestoneCategory === tab.key
                    ? 'bg-blue-600 text-white'
                    : 'bg-gray-200 text-gray-600'
                }`}
              >
                {tab.count}
              </span>
            </button>
          ))}
        </div>
      </div>

      {/* ── Separated Project & Milestone Cards ── */}
      {loading ? (
        <div className="space-y-4">
          {[...Array(3)].map((_, i) => (
            <div key={i} className="bg-white rounded-3xl border border-gray-200 p-6 space-y-4 shadow-xs">
              <div className="flex justify-between items-center">
                <Skeleton className="h-6 w-1/3 rounded-xl" />
                <Skeleton className="h-6 w-24 rounded-full" />
              </div>
              <Skeleton className="h-20 w-full rounded-2xl" />
              <Skeleton className="h-20 w-full rounded-2xl" />
            </div>
          ))}
        </div>
      ) : filteredContracts.length === 0 ? (
        <div className="text-center py-20 bg-white rounded-3xl border border-gray-200 p-8 shadow-sm">
          <BriefcaseIcon className="w-12 h-12 text-gray-300 mx-auto mb-3" />
          <h3 className="text-base font-bold text-gray-900">No matching milestones found</h3>
          <p className="text-xs text-gray-500 max-w-sm mx-auto mt-1">
            {contracts.length === 0
              ? 'When a client accepts your bid and funds a milestone, it will appear here ready for AI worklog generation.'
              : 'Try clearing your search or selecting another milestone category tab above.'}
          </p>
          {contracts.length > 0 && (
            <button
              type="button"
              onClick={() => {
                setMilestoneCategory('ALL')
                setSelectedContractId('ALL')
                setSearchQuery('')
              }}
              className="mt-5 inline-flex items-center gap-2 px-5 py-2.5 bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold rounded-xl shadow-sm transition-all cursor-pointer"
            >
              Reset Filters
            </button>
          )}
        </div>
      ) : (
        <div className="space-y-6">
          {filteredContracts.map(({ contract, totalMilestones, visibleMilestones }) => {
            const projectTitle = contract.project?.title || contract.project_title || contract.title || 'Untitled Project'
            const clientName = contract.client?.first_name
              ? `${contract.client.first_name} ${contract.client.last_name || ''}`.trim()
              : (contract.client_name || contract.client?.email || 'Direct Client')
            const amount = contract.agreed_amount || contract.total_amount || 0
            const completedCount = (contract.milestones || []).filter((m) => isApproved(m)).length

            return (
              <div
                key={contract.id}
                className="bg-white rounded-3xl border border-gray-200 shadow-sm overflow-hidden"
              >
                {/* Contract Header Strip */}
                <div className="px-6 py-4 bg-gray-50/70 border-b border-gray-100 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2.5 flex-wrap">
                      <span
                        className={`px-2.5 py-0.5 rounded-full text-[10px] font-extrabold uppercase tracking-wider border ${
                          contract.status === 'ACTIVE'
                            ? 'bg-blue-50 text-blue-700 border-blue-200'
                            : 'bg-gray-100 text-gray-600 border-gray-200'
                        }`}
                      >
                        {contract.status || 'ACTIVE'}
                      </span>
                      <h2 className="text-base font-bold text-gray-900 truncate">{projectTitle}</h2>
                    </div>

                    <div className="flex items-center gap-4 mt-1.5 text-xs text-gray-500">
                      <span className="inline-flex items-center gap-1.5">
                        {contract.client?.avatar ? (
                          <img
                            src={contract.client.avatar}
                            alt={clientName}
                            className="w-4 h-4 rounded-full object-cover"
                          />
                        ) : (
                          <UserCircleIcon className="w-4 h-4 text-gray-400" />
                        )}
                        <strong className="text-gray-700 font-semibold">{clientName}</strong>
                      </span>
                      <span>•</span>
                      <span>
                        Budget: <strong className="text-gray-800">{formatCurrency(amount)}</strong>
                      </span>
                      <span>•</span>
                      <span>
                        Completed: <strong className="text-gray-800">{completedCount}/{totalMilestones}</strong>
                      </span>
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={() => navigate(`/freelancer/contracts/${contract.id}`)}
                    className="self-start sm:self-center text-xs font-bold text-blue-600 hover:text-blue-700 hover:underline shrink-0 cursor-pointer"
                  >
                    View Contract Overview →
                  </button>
                </div>

                {/* Individual Separated Milestones List */}
                <div className="divide-y divide-gray-100">
                  {visibleMilestones.length === 0 ? (
                    <div className="p-6 flex items-center justify-between gap-4">
                      <p className="text-xs text-gray-500">
                        No payment milestones configured yet on this contract.
                      </p>
                      <button
                        type="button"
                        onClick={() => navigate(`/freelancer/worklogs/${contract.id}`)}
                        className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold cursor-pointer"
                      >
                        Open Workspace
                      </button>
                    </div>
                  ) : (
                    visibleMilestones.map((m, idx) => {
                      const badge = milestoneStatusMeta(m)
                      const stepNum = m.order || idx + 1
                      const pdfLink = extractPdfLink(m)
                      const revision = hasRevision(m)
                      const locked = !isInProgress(m) && !isSubmitted(m) && !isApproved(m)

                      return (
                        <div
                          key={m.id}
                          className={`p-5 sm:px-6 flex flex-col md:flex-row md:items-center justify-between gap-4 transition-colors ${
                            revision ? 'bg-rose-50/30' : 'hover:bg-gray-50/60'
                          }`}
                        >
                          <div className="flex items-start gap-3.5 min-w-0 flex-1">
                            <div
                              className={`w-8 h-8 rounded-xl flex items-center justify-center shrink-0 text-xs font-black mt-0.5 ${
                                isApproved(m)
                                  ? 'bg-emerald-600 text-white'
                                  : isSubmitted(m)
                                  ? 'bg-amber-500 text-white'
                                  : isInProgress(m)
                                  ? 'bg-blue-600 text-white'
                                  : 'bg-gray-200 text-gray-500'
                              }`}
                            >
                              M{stepNum}
                            </div>

                            <div className="min-w-0 flex-1 space-y-1">
                              <div className="flex items-center gap-2 flex-wrap">
                                <h3 className="text-sm font-bold text-gray-900">{m.title}</h3>
                                <span className={`text-[10px] font-bold px-2.5 py-0.5 rounded-full border ${badge.cls}`}>
                                  {badge.label}
                                </span>
                              </div>

                              {m.description && (
                                <p className="text-xs text-gray-500 line-clamp-1">{m.description}</p>
                              )}

                              {revision && (
                                <div className="mt-1.5 inline-flex items-start gap-1.5 text-[11px] text-rose-800 bg-rose-50 border border-rose-200 rounded-lg px-2.5 py-1">
                                  <ExclamationTriangleIcon className="w-3.5 h-3.5 text-rose-600 shrink-0 mt-0.5" />
                                  <span>
                                    <strong>Client feedback:</strong> {m.client_feedback}
                                  </span>
                                </div>
                              )}

                              <div className="flex items-center gap-3 text-[11px] text-gray-400 pt-0.5">
                                <span className="font-bold text-gray-700">{formatCurrency(m.amount || 0)}</span>
                                <span>•</span>
                                <span>Due: {m.due_date ? new Date(m.due_date).toLocaleDateString() : 'Flexible'}</span>
                              </div>
                            </div>
                          </div>

                          {/* Isolated Per-Milestone Action */}
                          <div className="flex items-center gap-2 shrink-0 md:pl-4">
                            {pdfLink && (isApproved(m) || isSubmitted(m)) && (
                              <a
                                href={pdfLink}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-white hover:bg-gray-50 text-gray-700 border border-gray-200 text-xs font-bold transition-colors"
                              >
                                <ArrowDownTrayIcon className="w-3.5 h-3.5" />
                                PDF
                              </a>
                            )}

                            {locked ? (
                              <span className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-gray-100 text-gray-400 border border-gray-200 text-xs font-bold">
                                <LockClosedIcon className="w-3.5 h-3.5" />
                                Awaiting Escrow
                              </span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => navigate(`/freelancer/worklogs/${contract.id}?milestone=${m.id}`)}
                                className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold shadow-xs transition-all cursor-pointer active:scale-98 ${
                                  isInProgress(m)
                                    ? 'bg-blue-600 hover:bg-blue-700 text-white shadow-blue-600/20'
                                    : 'bg-gray-100 hover:bg-gray-200 text-gray-800'
                                }`}
                              >
                                <SparklesIcon className="w-3.5 h-3.5" />
                                {isInProgress(m)
                                  ? revision
                                    ? 'Revise in AI Worklog'
                                    : 'Open AI Worklog'
                                  : isSubmitted(m)
                                  ? 'View Submission'
                                  : 'View Report'}
                                <ArrowRightIcon className="w-3.5 h-3.5" />
                              </button>
                            )}
                          </div>
                        </div>
                      )
                    })
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

export default FreelancerWorklogsPage
