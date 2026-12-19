"""
Activity Logging Services
Tracks user activities for audit and security purposes
"""
from django.db import transaction
from django.utils import timezone
from apps.users.models.models_extended import ActivityLog

@transaction.atomic
def log_activity(user, action_type, description="",
                 ip_address=None, user_agent="", metadata=None):
    """
    Log a user activity
    
    Args:
        user: User instance
        action_type: ActivityLog.ActionType value (e.g., 'LOGIN', 'PROJECT_CREATED')
        description: Human-readable description of the activity
        ip_address: User's IP address
        user_agent: User's browser/client info
        metadata: Additional data as dict
    
    Returns:
        ActivityLog instance
    """
    return ActivityLog.objects.create(
        user=user,
        action_type=action_type,
        description=description,
        ip_address=ip_address,
        user_agent=user_agent or "",
        metadata=metadata or {}
    )


def get_user_activity_log(user, limit=None, action_type=None):
    """
    Get activity log for a user
    
    Args:
        user: User instance
        limit: Optional maximum number of records to return
        action_type: Filter by ActivityLog.ActionType value
    
    Returns:
        QuerySet of ActivityLog
    """
    queryset = ActivityLog.objects.filter(user=user).select_related('user')
    
    if action_type:
        queryset = queryset.filter(action_type=action_type)
    
    queryset = queryset.order_by('-created_at')
    if limit is not None:
        return queryset[:limit]
    return queryset


def get_recent_logins(user, limit=10):
    """Get recent login activities for a user"""
    return ActivityLog.objects.filter(
        user=user,
        action_type=ActivityLog.ActionType.LOGIN
    ).select_related('user').order_by('-created_at')[:limit]


def get_security_events(user, limit=20):
    """Get security-related events for a user"""
    security_actions = [
        ActivityLog.ActionType.LOGIN,
        ActivityLog.ActionType.LOGOUT,
        ActivityLog.ActionType.PASSWORD_CHANGED,
    ]
    
    return ActivityLog.objects.filter(
        user=user,
        action_type__in=security_actions
    ).select_related('user').order_by('-created_at')[:limit]


def get_payment_activities(user, limit=20):
    """Get payment-related activities for a user"""
    payment_actions = [
        ActivityLog.ActionType.PAYMENT_MADE,
    ]
    
    return ActivityLog.objects.filter(
        user=user,
        action_type__in=payment_actions
    ).select_related('user').order_by('-created_at')[:limit]


def get_activity_summary(user, days=30):
    """
    Get activity summary for a user
    
    Returns:
        Dict with activity counts by action_type
    """
    from django.db.models import Count
    from datetime import timedelta
    
    since = timezone.now() - timedelta(days=days)
    
    summary = ActivityLog.objects.filter(
        user=user,
        created_at__gte=since
    ).values('action_type').annotate(
        count=Count('id')
    ).order_by('-count')
    
    return {item['action_type']: item['count'] for item in summary}


# Activity action constants aligned with ActivityLog.ActionType
class ActivityAction:
    LOGIN = ActivityLog.ActionType.LOGIN
    LOGOUT = ActivityLog.ActionType.LOGOUT
    PROJECT_CREATED = ActivityLog.ActionType.PROJECT_CREATED
    BID_PLACED = ActivityLog.ActionType.BID_PLACED
    CONTRACT_SIGNED = ActivityLog.ActionType.CONTRACT_SIGNED
    PAYMENT_MADE = ActivityLog.ActionType.PAYMENT_MADE
    REVIEW_POSTED = ActivityLog.ActionType.REVIEW_POSTED
    PROFILE_UPDATED = ActivityLog.ActionType.PROFILE_UPDATED
    PASSWORD_CHANGED = ActivityLog.ActionType.PASSWORD_CHANGED
    OTHER = ActivityLog.ActionType.OTHER
