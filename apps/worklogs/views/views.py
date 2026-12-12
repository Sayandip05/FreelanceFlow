from rest_framework import status, viewsets, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser
from asgiref.sync import sync_to_async
from apps.worklogs.models import WorkLog, WeeklyReport, DeliveryProof, Deliverable
from apps.worklogs.serializers import (
    WorkLogSerializer,
    WorkLogCreateSerializer,
    WorkLogUpdateSerializer,
    WeeklyReportSerializer,
    DeliveryProofSerializer,
    DeliverableSerializer,
    DeliverableCreateSerializer,
    DeliverableApprovalSerializer,
    FileUploadSerializer,
)
from apps.worklogs.services import (
    create_worklog,
    update_worklog,
    delete_worklog,
    generate_delivery_proof,
    create_deliverable_draft,
    submit_deliverable_for_review,
    approve_deliverable,
    reject_deliverable,
    update_deliverable_draft,
)
from apps.worklogs.selectors import (
    get_worklog_by_id,
    get_contract_worklogs,
    get_contract_weekly_reports,
    get_delivery_proof_by_contract,
)
from apps.worklogs.permissions import (
    IsWorkLogFreelancer,
    IsContractParticipant,
    IsContractFreelancer,
    IsContractClient,
)
from apps.bidding.models import Contract
from core.exceptions import ValidationError
class WorkLogViewSet(viewsets.ModelViewSet):
    """
    ViewSet for WorkLog operations.
    
    Endpoints:
    - GET /api/worklogs/ - List work logs
    - POST /api/worklogs/ - Create work log (freelancer only)
    - GET /api/worklogs/{id}/ - Get work log detail
    - PATCH /api/worklogs/{id}/ - Update work log (freelancer only)
    - DELETE /api/worklogs/{id}/ - Delete work log (freelancer only)
    """
    
    def get_queryset(self):
        user = self.request.user
        contract_id = self.request.query_params.get('contract')
        
        base_qs = WorkLog.objects.select_related(
            'freelancer',
            'freelancer__freelancer_profile',
            'freelancer__client_profile',
            'contract',
            'contract__bid__project',
            'contract__bid__project__client',
            'contract__bid__project__client__client_profile',
            'contract__bid__project__client__freelancer_profile',
            'contract__bid__freelancer',
            'contract__bid__freelancer__freelancer_profile',
            'contract__bid__freelancer__client_profile',
        ).prefetch_related(
            'contract__milestones',
            'contract__bid__project__skills'
        )
        
        if contract_id:
            base_qs = base_qs.filter(contract_id=contract_id)
        
        if user.role == 'FREELANCER':
            return base_qs.filter(freelancer=user)
        
        return base_qs.filter(
            contract__bid__project__client=user
        )
    
    def get_serializer_class(self):
        if self.action == 'create':
            return WorkLogCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return WorkLogUpdateSerializer
        return WorkLogSerializer
    
    def get_permissions(self):
        if self.action == 'create':
            return [permissions.IsAuthenticated()]
        elif self.action in ['update', 'partial_update', 'destroy']:
            return [permissions.IsAuthenticated(), IsWorkLogFreelancer()]
        return [permissions.IsAuthenticated(), IsContractParticipant()]
    
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        contract_id = request.query_params.get('contract')
        if not contract_id:
            return Response(
                {"error": "Contract ID required.", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        try:
            log = create_worklog(
                freelancer=request.user,
                contract_id=int(contract_id),
                log_date=serializer.validated_data['date'],
                description=serializer.validated_data['description'],
                hours_worked=serializer.validated_data['hours_worked'],
                screenshot_url=serializer.validated_data.get('screenshot_url', ''),
                reference_url=serializer.validated_data.get('reference_url', ''),
            )
            
            return Response(
                WorkLogSerializer(log).data,
                status=status.HTTP_201_CREATED,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )
    
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        log = self.get_object()
        serializer = self.get_serializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        
        try:
            updated_log = update_worklog(
                log=log,
                freelancer=request.user,
                description=serializer.validated_data.get('description'),
                hours_worked=serializer.validated_data.get('hours_worked'),
                screenshot_url=serializer.validated_data.get('screenshot_url'),
                reference_url=serializer.validated_data.get('reference_url'),
            )
            
            return Response(
                WorkLogSerializer(updated_log).data,
                status=status.HTTP_200_OK,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )
    
    def destroy(self, request, *args, **kwargs):
        log = self.get_object()
        
        try:
            delete_worklog(log, request.user)
            return Response(
                {"message": "Work log deleted successfully."},
                status=status.HTTP_200_OK,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )


class WeeklyReportViewSet(viewsets.ReadOnlyModelViewSet):
    """
    ViewSet for WeeklyReport operations (read-only).
    """
    serializer_class = WeeklyReportSerializer
    permission_classes = [permissions.IsAuthenticated, IsContractParticipant]
    
    def get_queryset(self):
        contract_id = self.request.query_params.get('contract')
        user = self.request.user
        
        base_qs = WeeklyReport.objects.select_related(
            'contract',
            'contract__bid__project',
            'contract__bid__project__client',
            'contract__bid__project__client__client_profile',
            'contract__bid__project__client__freelancer_profile',
            'contract__bid__freelancer',
            'contract__bid__freelancer__freelancer_profile',
            'contract__bid__freelancer__client_profile',
        ).prefetch_related(
            'contract__milestones',
            'contract__bid__project__skills'
        )
        
        if contract_id:
            if user.role == 'FREELANCER':
                return base_qs.filter(contract_id=contract_id, contract__bid__freelancer=user)
            return base_qs.filter(contract_id=contract_id, contract__bid__project__client=user)
        
        if user.role == 'FREELANCER':
            return base_qs.filter(contract__bid__freelancer=user)
        
        return base_qs.filter(contract__bid__project__client=user)


class DeliveryProofViewSet(viewsets.ViewSet):
    """
    ViewSet for DeliveryProof operations.
    """
    permission_classes = [permissions.IsAuthenticated, IsContractParticipant]
    
    def retrieve(self, request, pk=None):
        """Get delivery proof for a contract."""
        proof = get_delivery_proof_by_contract(pk)
        
        if not proof:
            return Response(
                {"error": "Delivery proof not found.", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        
        self.check_object_permissions(request, proof)
        serializer = DeliveryProofSerializer(proof)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def generate(self, request, pk=None):
        """Generate delivery proof for a contract."""
        try:
            contract = Contract.objects.get(id=pk)
            if request.user not in [contract.bid.freelancer, contract.bid.project.client]:
                return Response(
                    {"error": "You are not part of this contract.", "code": "permission_denied"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            proof = generate_delivery_proof(pk)
            return Response(
                DeliveryProofSerializer(proof).data,
                status=status.HTTP_201_CREATED,
            )
        except Contract.DoesNotExist:
            return Response(
                {"error": "Contract not found.", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )


class DeliverableViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Deliverable operations.
    
    Endpoints:
    - GET /api/worklogs/deliverables/ - List deliverables
    - POST /api/worklogs/deliverables/ - Create deliverable draft
    - GET /api/worklogs/deliverables/{id}/ - Get deliverable detail
    - PATCH /api/worklogs/deliverables/{id}/ - Update deliverable draft
    - POST /api/worklogs/deliverables/{id}/submit/ - Submit for review
    - POST /api/worklogs/deliverables/{id}/approve/ - Approve (client only)
    - POST /api/worklogs/deliverables/{id}/reject/ - Reject (client only)
    """
    
    def get_queryset(self):
        user = self.request.user
        contract_id = self.request.query_params.get('contract')
        
        queryset = Deliverable.objects.all()
        
        if contract_id:
            queryset = queryset.filter(contract_id=contract_id)
        
        if user.role == 'FREELANCER':
            queryset = queryset.filter(freelancer=user)
        else:
            queryset = queryset.filter(contract__bid__project__client=user)
        
        return queryset.select_related(
            'freelancer',
            'freelancer__freelancer_profile',
            'freelancer__client_profile',
            'reviewed_by',
            'reviewed_by__freelancer_profile',
            'reviewed_by__client_profile',
            'contract',
            'contract__bid__project',
            'contract__bid__project__client',
            'contract__bid__project__client__client_profile',
            'contract__bid__project__client__freelancer_profile',
            'contract__bid__freelancer',
            'contract__bid__freelancer__freelancer_profile',
            'contract__bid__freelancer__client_profile',
        ).prefetch_related(
            'contract__milestones',
            'contract__bid__project__skills'
        )
    
    def get_serializer_class(self):
        if self.action == 'create':
            return DeliverableCreateSerializer
        return DeliverableSerializer
    
    def get_permissions(self):
        if self.action in ['approve', 'reject']:
            return [permissions.IsAuthenticated(), IsContractClient()]
        elif self.action in ['submit', 'update', 'partial_update', 'destroy']:
            return [permissions.IsAuthenticated(), IsContractFreelancer()]
        return [permissions.IsAuthenticated(), IsContractParticipant()]
    
    def create(self, request, *args, **kwargs):
        """Create a deliverable from AI chat."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        contract_id = request.query_params.get('contract')
        if not contract_id:
            return Response(
                {"error": "Contract ID required.", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        try:
            deliverable = create_deliverable_draft(
                freelancer=request.user,
                contract_id=int(contract_id),
                title=serializer.validated_data['title'],
                description=serializer.validated_data['description'],
                ai_chat_transcript=serializer.validated_data.get('ai_chat_transcript', []),
                ai_generated_report=serializer.validated_data.get('ai_generated_report', ''),
                hours_logged=serializer.validated_data.get('hours_logged', 0),
                attached_files=serializer.validated_data.get('attached_files', []),
            )
            
            return Response(
                DeliverableSerializer(deliverable).data,
                status=status.HTTP_201_CREATED,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )
    
    @action(detail=True, methods=['post'])
    def submit(self, request, pk=None):
        """Submit deliverable for client review."""
        deliverable = self.get_object()
        
        try:
            deliverable = submit_deliverable_for_review(deliverable, request.user)
            return Response(
                DeliverableSerializer(deliverable).data,
                status=status.HTTP_200_OK,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )
    
    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        """Approve deliverable (client only)."""
        deliverable = self.get_object()
        serializer = DeliverableApprovalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        try:
            deliverable = approve_deliverable(
                deliverable=deliverable,
                client=request.user,
                feedback=serializer.validated_data.get('feedback', '')
            )
            return Response(
                DeliverableSerializer(deliverable).data,
                status=status.HTTP_200_OK,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )
    
    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        """Reject or request revision for deliverable (client only)."""
        deliverable = self.get_object()
        serializer = DeliverableApprovalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        action_type = serializer.validated_data.get('action', 'reject')
        feedback = serializer.validated_data.get('feedback', '')
        
        try:
            deliverable = reject_deliverable(
                deliverable=deliverable,
                client=request.user,
                feedback=feedback,
                request_revision=(action_type == 'request_revision')
            )
            return Response(
                DeliverableSerializer(deliverable).data,
                status=status.HTTP_200_OK,
            )
        except ValidationError as e:
            return Response(
                {"error": e.message, "code": e.code, "field": e.field},
                status=status.HTTP_400_BAD_REQUEST,
            )


class FileUploadViewSet(viewsets.ViewSet):
    """
    ViewSet for file uploads (screenshots, attachments).
    
    Endpoints:
    - POST /api/worklogs/upload/ - Upload a file
    """
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]
    
    @action(detail=False, methods=['post'])
    def upload(self, request):
        """Upload a file and return the URL."""
        serializer = FileUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        file_obj = serializer.validated_data['file']
        
        # Validate file type
        allowed_types = ['image/jpeg', 'image/png', 'image/gif', 'application/pdf']
        if file_obj.content_type not in allowed_types:
            return Response(
                {"error": "Invalid file type. Allowed: JPG, PNG, GIF, PDF", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        # Validate file size (max 10MB)
        if file_obj.size > 10 * 1024 * 1024:
            return Response(
                {"error": "File too large. Max size: 10MB", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        # Save file and generate URL
        import uuid
        import os
        from django.utils.text import get_valid_filename
        from django.conf import settings
        
        # Sanitize filename to prevent path traversal
        ext = os.path.splitext(file_obj.name)[1].lower() or '.jpg'
        safe_filename = f"{uuid.uuid4().hex}{ext}"
        relative_path = f"worklogs/uploads/{request.user.id}/{safe_filename}"
        
        connection_string = getattr(settings, 'AZURE_STORAGE_CONNECTION_STRING', '')
        container_name = getattr(settings, 'AZURE_CONTAINER_NAME', 'media')
        
        uploaded_to_azure = False
        file_url = None

        if connection_string:
            try:
                from azure.storage.blob import BlobServiceClient, ContentSettings
                blob_service = BlobServiceClient.from_connection_string(
                    connection_string,
                    connection_timeout=3,
                    read_timeout=3
                )
                container_client = blob_service.get_container_client(container_name)
                content_settings = ContentSettings(content_type=file_obj.content_type)
                
                container_client.upload_blob(
                    name=relative_path,
                    data=file_obj.read(),
                    overwrite=True,
                    content_settings=content_settings,
                )
                account_name = blob_service.account_name
                file_url = f"https://{account_name}.blob.core.windows.net/{container_name}/{relative_path}"
                uploaded_to_azure = True
            except Exception as exc:
                import logging
                logger = logging.getLogger("apps.worklogs")
                logger.warning("Azure deliverable file upload failed (falling back to local): %s", exc)

        if not uploaded_to_azure:
            # Local fallback: save to MEDIA_ROOT
            from django.core.files.storage import default_storage
            from django.core.files.base import ContentFile
            file_obj.seek(0)
            saved_path = default_storage.save(relative_path, ContentFile(file_obj.read()))
            file_url = default_storage.url(saved_path)
            
            # Make sure local fallback has absolute URL with host if it's relative
            if file_url.startswith('/'):
                backend_url = getattr(settings, 'BACKEND_URL', 'http://localhost:8000').rstrip('/')
                file_url = f"{backend_url}{file_url}"
        
        return Response({
            "url": file_url,
            "filename": file_obj.name,
            "size": file_obj.size,
        }, status=status.HTTP_201_CREATED)
