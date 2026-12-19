import axios from 'axios'

const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || 'http://localhost:8000/api',
  headers: {
    'Content-Type': 'application/json',
  },
})

// Request interceptor to add auth token
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('access_token')
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => Promise.reject(error)
)

// Shared in-flight refresh promise prevents concurrent 401 calls from reusing a rotated/blacklisted refresh token
let refreshPromise = null

// Response interceptor to handle token refresh
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config

    if (error.response?.status === 401 && originalRequest && !originalRequest._retry) {
      originalRequest._retry = true
      const refreshToken = localStorage.getItem('refresh_token')

      if (refreshToken) {
        try {
          if (!refreshPromise) {
            refreshPromise = axios
              .post(
                `${import.meta.env.VITE_API_URL || 'http://localhost:8000/api'}/users/token/refresh/`,
                { refresh: refreshToken }
              )
              .then((res) => {
                const { access, refresh } = res.data
                localStorage.setItem('access_token', access)
                if (refresh) {
                  localStorage.setItem('refresh_token', refresh)
                }
                return access
              })
              .finally(() => {
                refreshPromise = null
              })
          }

          const newAccess = await refreshPromise
          originalRequest.headers.Authorization = `Bearer ${newAccess}`
          return api(originalRequest)
        } catch (refreshError) {
          // Refresh failed, logout user
          localStorage.removeItem('access_token')
          localStorage.removeItem('refresh_token')
          window.location.href = '/login'
          return Promise.reject(refreshError)
        }
      }
    }

    return Promise.reject(error)
  }
)

export default api
