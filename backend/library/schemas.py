from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from .metadata import (
    DESCRIPTION_MAX_LENGTH,
    PROVENANCE_URL_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    SUBJECTS_MAX_ITEMS,
    SUBTITLE_MAX_LENGTH,
)

EnrichmentField = Literal[
    "title",
    "subtitle",
    "authors",
    "publisher",
    "year",
    "language",
    "edition",
    "page_count",
    "description",
    "subjects",
    "cover_url",
]


class EnrichmentCatalogOut(Schema):
    items: list[dict[str, Any]]
    total: int
    incomplete: int
    counts: dict[str, int]
    page: int
    page_size: int


class EnrichmentRateLimitedOut(Schema):
    detail: str


class EditionDiscoveryIn(Schema):
    pass


class EditionCandidateOut(Schema):
    record_type: Literal["edition"]
    source: str
    source_id: str
    attributes: dict[str, Any]
    edition_ref: str = Field(max_length=128 * 1024)


class EditionDiscoveryOut(Schema):
    items: list[EditionCandidateOut]
    provider_limits: list[dict[str, Any]] = Field(default_factory=list)
    usage_summary: list[dict[str, Any]] = Field(default_factory=list)


class EnrichmentPreviewIn(Schema):
    fields: list[EnrichmentField] = Field(min_length=1, max_length=11)
    edition_ref: str | None = Field(default=None, max_length=128 * 1024)


class EnrichmentPreviewOut(Schema):
    preview_token: str = Field(max_length=128 * 1024)
    expires_at: datetime
    per_field: dict[str, dict[str, Any]]
    provider_limits: list[dict[str, Any]] = Field(default_factory=list)
    usage_summary: list[dict[str, Any]] = Field(default_factory=list)


class EnrichmentApplyIn(Schema):
    preview_token: str = Field(max_length=128 * 1024)
    selected_fields: list[EnrichmentField] = Field(max_length=11)


class EnrichmentApplyOut(Schema):
    applied: list[str]
    preserved: list[str]
    conflicts: list[str]
    cover_status: str
    provider_limits: list[dict[str, Any]] = Field(default_factory=list)
    usage_summary: list[dict[str, Any]] = Field(default_factory=list)
    book: dict[str, Any]


class ProvenanceEntry(Schema):
    model_config = ConfigDict(extra="forbid")

    alternatives: list[str] = Field(default_factory=list, max_length=4)
    source: str = Field(min_length=1, max_length=40)
    source_id: str = Field(default="", max_length=300)
    url: str = Field(default="", max_length=PROVENANCE_URL_MAX_LENGTH)
    record_type: Literal["edition", "work"] | None = None


class BookIn(Schema):
    provenance: dict[str, ProvenanceEntry] = Field(default_factory=dict, max_length=12)
    page_count: int | None = Field(default=None, ge=1, le=2147483647)
    title: str = Field(min_length=1, max_length=300)
    subtitle: str = Field(default="", max_length=SUBTITLE_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    subjects: list[Annotated[str, Field(max_length=SUBJECT_MAX_LENGTH)]] = Field(
        default_factory=list, max_length=SUBJECTS_MAX_ITEMS
    )
    authors: list[str] = Field(min_length=1)
    isbn: str = ""
    publisher: str = ""
    edition: str = ""
    year: str = ""
    language: str = ""
    cover_url: str = ""
    source: str = ""
    source_id: str = ""
    tag_ids: list[int] = Field(default_factory=list)


class SearchCandidateOut(Schema):
    """Unpersisted bibliographic metadata returned by the shared search flow."""

    title: str
    subtitle: str = ""
    description: str = ""
    subjects: list[str] = Field(default_factory=list)
    authors: list[str] = Field(default_factory=list)
    isbn: str = ""
    publisher: str = ""
    edition: str = ""
    year: str = ""
    language: str = ""
    page_count: int | None = None
    cover_url: str = ""
    source: str = ""
    source_id: str = ""
    provenance: dict[str, ProvenanceEntry] = Field(default_factory=dict)
    metadata_attribution_name: str = ""
    metadata_attribution_url: str = ""
    attribution_name: str = ""
    attribution_url: str = ""


class CopyIn(Schema):
    book_id: int
    location_id: int | None = None
    acquired_on: date | None = None


class BookEditIn(BookIn):
    cover_public_id: str | None = None


class LocationIn(Schema):
    name: str = Field(min_length=1, max_length=150)
    parent_id: int | None = None


class NameIn(Schema):
    name: str = Field(min_length=1, max_length=60)


class BulkLocation(Schema):
    copy_ids: list[int] = Field(min_length=1, max_length=1000)
    location_id: int | None = None


class PersonIn(Schema):
    name: str = Field(min_length=1, max_length=150)
    phone: str = Field(min_length=1, max_length=40)
    email: str = ""
    archived: bool = False


class LoanIn(Schema):
    copy_id: int
    person_id: int
    started_on: date | None = None
    due_on: date | None = None


class ReturnIn(Schema):
    returned_on: date


class RetireIn(Schema):
    reason: str


class ImportAction(Schema):
    id: int
    action: str = "import"


class ImportActions(Schema):
    actions: list[ImportAction] = Field(max_length=25)


class LibibImportPreviewOut(Schema):
    id: int


class LibibImportFileOut(Schema):
    id: int
    name: str
    collection: str
    total_rows: int
    completed: int
    status: Literal["ready", "error"]
    error: str
    unknown_columns: list[str]


class LibibImportRowDataOut(Schema):
    title: str
    authors: list[str]
    isbn: str
    publisher: str
    year: str
    page_count: int | None
    collection: str
    tag_names: list[str]
    copies: int
    not_imported_fields: list[str]
    status: Literal["valid", "invalid", "incompatible"]
    errors: list[str]
    warnings: list[str]
    existing: bool
    already_imported: bool
    possible_duplicate: bool
    processing_error: str
    copies_added: int


class LibibImportRowOut(Schema):
    id: int
    file_id: int | None
    file_row_number: int | None
    data: LibibImportRowDataOut
    result: str


class LibibImportDetailsOut(Schema):
    id: int
    files: list[LibibImportFileOut]
    rows: list[LibibImportRowOut]


class LibibImportSessionOut(Schema):
    id: int
    created_at: datetime
    total: int
    completed: int


class LibibImportProcessResult(Schema):
    id: int
    result: Literal[
        "created",
        "copied",
        "already_imported",
        "existing",
        "skipped",
        "invalid",
        "incompatible",
        "error",
    ]
    copies_added: int | None = None
    errors: list[str] | None = None
    message: str | None = None


class MediaIn(Schema):
    public_id: str


class CopyUpdate(Schema):
    location_id: int | None = None
    acquired_on: date


class TagOut(Schema):
    id: int
    name: str


class CopyOut(Schema):
    id: int
    book_id: int
    number: int
    location_id: int | None
    acquired_on: str
    state: str
    on_loan: bool


class PublicBookOut(Schema):
    metadata_attribution_name: str = ""
    metadata_attribution_url: str = ""
    page_count: int | None = None
    attribution_name: str = ""
    attribution_url: str = ""
    id: int
    title: str
    subtitle: str
    description: str
    subjects: list[str]
    authors: list[str]
    isbn: str
    publisher: str
    edition: str
    year: str
    language: str
    cover_url: str
    tags: list[TagOut]
    available: bool


class BookOut(PublicBookOut):
    provenance: dict[str, ProvenanceEntry] = Field(default_factory=dict)
    is_desired: bool
    can_delete: bool
    copies: list[CopyOut]
    source: str
    source_id: str


class CatalogOut(Schema):
    items: list[BookOut]
    total: int
    page: int
    page_size: int


class PublicCatalogOut(Schema):
    name: str
    items: list[PublicBookOut]
    total: int


class CatalogPreferencesIn(Schema):
    catalog_view: Literal["covers", "cards", "list"]
    cover_columns: int = Field(ge=3, le=10)


class LibraryNameIn(Schema):
    name: str = Field(max_length=150)


class LibraryCreateIn(Schema):
    name: str = Field(min_length=1, max_length=150)


class LibraryNameOut(Schema):
    name: str


class LibrarySummaryOut(Schema):
    id: int
    name: str
    role: Literal["admin", "member"]


class LibraryCreationInviteCreateIn(Schema):
    email: str = Field(default="", max_length=254)


class LibraryCreationInviteOut(Schema):
    id: int
    email: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    status: Literal["pending", "accepted", "expired", "revoked"]
    created_library: LibrarySummaryOut | None = None


class LibraryCreationInviteCreateOut(Schema):
    id: int
    invite_url: str
    expires_at: datetime


class LibraryCreationInvitePrepareIn(Schema):
    token: str = Field(min_length=20, max_length=128)


class LibraryCreationInvitePreviewOut(Schema):
    pending: bool
    email: str = ""
    expires_at: datetime | None = None


class LibraryCreationInviteConsumeIn(Schema):
    name: str = Field(min_length=1, max_length=150)


class LibraryMemberOut(Schema):
    user_id: int
    name: str
    email: str
    avatar_url: str
    role: Literal["admin", "member"]
    joined_at: datetime | None
    is_current_user: bool
    can_change_role: bool
    can_remove: bool
    can_leave: bool


class MemberDirectoryOut(Schema):
    members: list[LibraryMemberOut]
    current_membership: LibraryMemberOut
    can_manage: bool


class MemberRoleIn(Schema):
    role: Literal["admin", "member"]


class LibraryInviteOut(Schema):
    id: int
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    status: Literal["pending", "accepted", "expired", "revoked"]


class LibraryInviteCreateOut(Schema):
    id: int
    invite_url: str
    expires_at: datetime


class LibraryInvitePrepareIn(Schema):
    token: str = Field(min_length=20, max_length=128)


class LibraryInvitePreviewOut(Schema):
    pending: bool
    library_name: str | None = None
    expires_at: datetime | None = None


class LibraryInviteAcceptOut(Schema):
    library_id: int
    library_name: str
    already_member: bool


class CsrfOut(Schema):
    csrf: str


class SessionOut(Schema):
    user_id: int
    catalog_view: Literal["covers", "cards", "list"] = "covers"
    cover_columns: int = 7
    avatar_url: str
    name: str
    email: str
    technical: bool
    can_create_libraries: bool
    libraries: list[LibrarySummaryOut]
    library: str | None
    csrf: str


class ShareStatusOut(Schema):
    active: bool


class LocationOut(Schema):
    id: int
    name: str
    parent_id: int | None


class PersonOut(Schema):
    id: int
    name: str
    phone: str
    email: str
    archived: bool


class LoanOut(Schema):
    metadata_attribution_name: str = ""
    metadata_attribution_url: str = ""
    cover_url: str = ""
    attribution_name: str = ""
    attribution_url: str = ""
    id: int
    copy_id: int
    copy_number: int
    title: str
    person_id: int
    person_name: str
    started_on: str
    due_on: str
    returned_on: str | None
    state: str
    overdue: bool


class RegistrationIn(Schema):
    target: Literal["collection", "wishlist"] = "collection"
    key: UUID
    book: BookIn
    existing_book_id: int | None = None
    location_id: int | None = None
    acquired_on: date | None = None


class RegistrationOut(Schema):
    book_id: int
    copy_id: int | None
    number: int | None
