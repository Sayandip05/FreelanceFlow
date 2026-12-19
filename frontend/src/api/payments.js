import api from './axiosConfig'

export const paymentsAPI = {
  // Get all payments for user
  getPayments: () => api.get('/payments/'),

  // Get single payment
  getPayment: (id) => api.get(`/payments/${id}/`),

  // Get payment by contract
  getPaymentByContract: (contractId) => 
    api.get('/payments/', { params: { contract: contractId } })
      .then(res => res.data.results?.[0] || res.data[0]),

  // Create escrow (client only)
  createEscrow: (contractId) =>
    api.post('/payments/escrow/', { contract_id: contractId }),

  // Verify Razorpay payment
  verifyPayment: (data) =>
    api.post('/payments/verify/', data),

  // Release payment (client only)
  releasePayment: (contractId) =>
    api.post('/payments/release/', { contract_id: contractId }),

  // Milestone APIs
  getMilestones: (contractId) =>
    api.get(`/payments/milestones/${contractId}/milestones/`),

  createMilestone: (contractId, data) =>
    api.post(`/payments/milestones/${contractId}/milestones/`, data),

  clearMilestones: (contractId) =>
    api.post(`/payments/milestones/${contractId}/clear/`),

  completeMilestone: (milestoneId, data = {}) =>
    api.post(`/payments/milestones/${milestoneId}/complete/`, data),

  fundMilestone: (milestoneId) =>
    api.post(`/payments/milestones/${milestoneId}/fund/`),

  releaseMilestone: (milestoneId) =>
    api.post(`/payments/milestones/${milestoneId}/release/`),

  rejectMilestone: (milestoneId, feedback = '') =>
    api.post(`/payments/milestones/${milestoneId}/reject/`, { feedback }),

  claimOverdueRefund: (milestoneId, reason = '') =>
    api.post(`/payments/milestones/${milestoneId}/claim-refund/`, { reason }),

  getMilestoneProgress: (contractId) =>
    api.get(`/payments/milestones/${contractId}/milestone-progress/`),

  // Dispute APIs
  raiseDispute: (contractId, reason, description) =>
    api.post('/payments/disputes/', { contract_id: contractId, reason, description }),

  // Termination APIs
  terminateContract: (contractId, reason, explanation) =>
    api.post(`/bidding/contracts/${contractId}/terminate/`, { reason, explanation }),

  // Wallet APIs
  getWallet: () => api.get('/payments/wallet/'),
  withdrawFunds: (amount) => api.post('/payments/wallet/withdraw/', { amount }),

  // Client Wallet APIs
  getClientWallet: () => api.get('/payments/client-wallet/'),
  depositClientWallet: (amount, autoFundMilestoneId = null) => 
    api.post('/payments/client-wallet/deposit/', { amount, auto_fund_milestone_id: autoFundMilestoneId }),
  confirmClientDeposit: (orderId, paymentId, signature = null) =>
    api.post('/payments/client-wallet/deposit/confirm/', {
      razorpay_order_id: orderId,
      razorpay_payment_id: paymentId,
      ...(signature ? { razorpay_signature: signature } : {}),
    }),
  fundMilestoneFromWallet: (milestoneId) =>
    api.post(`/payments/milestones/${milestoneId}/fund-from-wallet/`),
  
  // Invoice / Receipt Async Generation
  generateReceipt: (txId, type = 'payment') => 
    api.get(`/payments/transactions/${txId}/receipt/?type=${type}`),
}

export default paymentsAPI
