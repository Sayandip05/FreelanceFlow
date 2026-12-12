"""
Serializers for AI Worklog & Milestone Report System.
"""
from rest_framework import serializers
from apps.worklogs.models import AIReportDraft, Deliverable


class AIDraftSerializer(serializers.ModelSerializer):
    milestone_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = AIReportDraft
        fields = [
            "id",
            "milestone_id",
            "title",
            "section_summary",
            "section_deliverables",
            "section_next_steps",
            "hours_worked",
            "status",
            "pdf_url",
            "last_error",
            "approved_at",
            "created_at",
            "updated_at",
        ]


class AIGenerateRequestSerializer(serializers.Serializer):
    contract = serializers.IntegerField(required=True)
    milestone_id = serializers.IntegerField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    force_regenerate = serializers.BooleanField(required=False, default=False)


class AIApproveRequestSerializer(serializers.Serializer):
    contract = serializers.IntegerField(required=True)
    draft_id = serializers.IntegerField(required=False, allow_null=True)
    milestone_id = serializers.IntegerField(required=False, allow_null=True)
    draft_data = serializers.DictField(required=False, allow_null=True)


class AIContextDeliverableSerializer(serializers.ModelSerializer):
    class Meta:
        model = Deliverable
        fields = [
            "id",
            "title",
            "description",
            "status",
            "hours_logged",
            "submitted_at",
            "reviewed_at",
            "created_at",
        ]


class AIContextBundleSerializer(serializers.Serializer):
    contract = serializers.DictField()
    deliverables = AIContextDeliverableSerializer(many=True)
    milestones = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    stats = serializers.DictField()
    previous_reports = serializers.ListField()
    active_draft = AIDraftSerializer(allow_null=True)
    milestone_drafts = AIDraftSerializer(many=True, required=False, default=list)
    qdrant_status = serializers.DictField()
