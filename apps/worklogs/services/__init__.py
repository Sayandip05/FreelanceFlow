from apps.worklogs.tasks import notify_client_log_submitted, generate_proof_pdf_task  # re-export for patching
from .services import (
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
from .services_timeoff import (
    request_timeoff,
    approve_timeoff,
    reject_timeoff,
    get_pending_timeoffs,
)
from .pdf_service import (
    generate_weekly_report_pdf,
    generate_delivery_proof_pdf,
    upload_to_azure_blob,
)
from .qdrant_service import (
    initialize_collection,
    query_context,
    add_feedback,
    get_collection_name,
    upsert_milestone_summary,
    delete_contract_collection,
)
from .ai_service import (
    generate_milestone_worklog_draft,
    compile_and_submit_milestone_draft,
)
