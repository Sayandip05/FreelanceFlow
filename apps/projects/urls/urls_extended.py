"""
URL Configuration for Extended Project Features
"""
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from apps.projects.views.views_extended import ProjectBookmarkViewSet
router = DefaultRouter()
router.include_root_view = False
router.register(r'bookmarks', ProjectBookmarkViewSet, basename='bookmark')

urlpatterns = [
    path('', include(router.urls)),
]
