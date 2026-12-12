"""Initial 18-table schema baseline for portal-backend.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-26 22:05:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

from portal.database import (
    Binary32,
    MediumText,
    UBigInt,
    UInt,
    UTCDateTime,
    UTinyInt,
    bin_varchar,
)

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MYSQL_OPTS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


def _pk_col() -> sa.Column[int]:
    return sa.Column(
        "id",
        sa.BigInteger()
        .with_variant(sa.Integer(), "sqlite")
        .with_variant(mysql.BIGINT(unsigned=True), "mysql"),
        primary_key=True,
        autoincrement=True,
        nullable=False,
    )


def upgrade() -> None:
    # 1. departments
    op.create_table(
        "departments",
        _pk_col(),
        sa.Column("code", bin_varchar(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("code", name="uk_departments_code"),
        **MYSQL_OPTS,
    )
    op.create_index("ix_departments_name", "departments", ["name"])

    # 2. research_groups
    op.create_table(
        "research_groups",
        _pk_col(),
        sa.Column(
            "department_id",
            UBigInt,
            sa.ForeignKey(
                "departments.id",
                ondelete="SET NULL",
                name="fk_research_groups_department_id_departments",
            ),
            nullable=True,
        ),
        sa.Column("code", bin_varchar(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("code", name="uk_research_groups_code"),
        **MYSQL_OPTS,
    )
    op.create_index("ix_research_groups_department_id", "research_groups", ["department_id"])
    op.create_index("ix_research_groups_name", "research_groups", ["name"])

    # 3. users
    op.create_table(
        "users",
        _pk_col(),
        sa.Column("employee_no", bin_varchar(64), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(254), nullable=True),
        sa.Column(
            "department_id",
            UBigInt,
            sa.ForeignKey(
                "departments.id",
                ondelete="SET NULL",
                name="fk_users_department_id_departments",
            ),
            nullable=True,
        ),
        sa.Column(
            "primary_group_id",
            UBigInt,
            sa.ForeignKey(
                "research_groups.id",
                ondelete="SET NULL",
                name="fk_users_primary_group_id_research_groups",
            ),
            nullable=True,
        ),
        sa.Column("job_title_code", sa.String(128), nullable=True),
        sa.Column("role_code", sa.String(32), nullable=False, server_default="researcher"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("authz_revision", UBigInt, nullable=False, server_default="1"),
        sa.Column("row_version", UBigInt, nullable=False, server_default="1"),
        sa.Column("last_login_at", UTCDateTime, nullable=True),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("employee_no", name="uk_users_employee_no"),
        **MYSQL_OPTS,
    )
    op.create_index("ix_users_department_id", "users", ["department_id"])
    op.create_index("ix_users_primary_group_id", "users", ["primary_group_id"])

    # 4. user_auth_identities
    op.create_table(
        "user_auth_identities",
        _pk_col(),
        sa.Column(
            "user_id",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
                name="fk_user_auth_identities_user_id_users",
            ),
            nullable=False,
        ),
        sa.Column("auth_type", sa.String(24), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=True),
        sa.Column("issuer_hash", Binary32, nullable=True),
        sa.Column("subject", bin_varchar(128), nullable=True),
        sa.Column("username", bin_varchar(128), nullable=True),
        sa.Column("password_hash", sa.String(1024), nullable=True),
        sa.Column("is_verified", UTinyInt, nullable=False, server_default="1"),
        sa.Column("last_used_at", UTCDateTime, nullable=True),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("auth_type", "issuer_hash", "subject", name="uk_auth_ext"),
        sa.UniqueConstraint("auth_type", "username", name="uk_auth_local"),
        **MYSQL_OPTS,
    )
    op.create_index("ix_user_auth_identities_user_id", "user_auth_identities", ["user_id"])

    # 5. user_platform_credentials
    op.create_table(
        "user_platform_credentials",
        _pk_col(),
        sa.Column(
            "user_id",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
                name="fk_user_platform_credentials_user_id_users",
            ),
            nullable=False,
        ),
        sa.Column("platform_code", sa.String(32), nullable=False),
        sa.Column("external_user_id", sa.String(128), nullable=True),
        sa.Column("bound_employee_no", sa.String(64), nullable=True),
        sa.Column("bound_origin", sa.String(255), nullable=False),
        sa.Column("encrypted_secret", sa.Text(), nullable=False),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("user_id", "platform_code", name="uk_user_plat"),
        **MYSQL_OPTS,
    )

    # 6. platforms
    op.create_table(
        "platforms",
        _pk_col(),
        sa.Column("code", bin_varchar(32), nullable=False),
        sa.Column("slug", sa.String(32), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("short_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("color", sa.String(24), nullable=False, server_default="blue"),
        sa.Column("summary", sa.String(300), nullable=False, server_default=""),
        sa.Column("ref_label", sa.String(120), nullable=False, server_default=""),
        sa.Column("state", sa.String(24), nullable=False, server_default="connected"),
        sa.Column("enabled", UTinyInt, nullable=False, server_default="1"),
        sa.Column("base_url", sa.String(2048), nullable=False, server_default=""),
        sa.Column("entry_url", sa.String(2048), nullable=True),
        sa.Column("auth_label", sa.String(64), nullable=False, server_default=""),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("row_version", UBigInt, nullable=False, server_default="1"),
        sa.Column(
            "updated_by",
            UBigInt,
            sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_platforms_updated_by_users"),
            nullable=True,
        ),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("code", name="uk_platforms_code"),
        **MYSQL_OPTS,
    )

    # 7. platform_features
    op.create_table(
        "platform_features",
        _pk_col(),
        sa.Column(
            "platform_id",
            UBigInt,
            sa.ForeignKey(
                "platforms.id",
                ondelete="CASCADE",
                name="fk_platform_features_platform_id_platforms",
            ),
            nullable=False,
        ),
        sa.Column("feature_code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(300), nullable=False, server_default=""),
        sa.Column("ref_label", sa.String(64), nullable=False, server_default=""),
        sa.Column("entry_url", sa.String(2048), nullable=True),
        sa.Column("enabled", UTinyInt, nullable=False, server_default="1"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("row_version", UBigInt, nullable=False, server_default="1"),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("platform_id", "feature_code", name="uk_pf_code"),
        **MYSQL_OPTS,
    )

    # 8. system_settings
    op.create_table(
        "system_settings",
        sa.Column("id", UTinyInt, primary_key=True, nullable=False),
        sa.Column("message_types", sa.JSON(), nullable=False),
        sa.Column("manual_library_version", UBigInt, nullable=False, server_default="1"),
        sa.Column("row_version", UBigInt, nullable=False, server_default="1"),
        sa.Column(
            "updated_by",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="SET NULL",
                name="fk_system_settings_updated_by_users",
            ),
            nullable=True,
        ),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        **MYSQL_OPTS,
    )

    # 9. news_categories
    op.create_table(
        "news_categories",
        _pk_col(),
        sa.Column("code", bin_varchar(24), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_visible", UTinyInt, nullable=False, server_default="1"),
        sa.Column("row_version", UInt, nullable=False, server_default="1"),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("code", name="uk_news_categories_code"),
        **MYSQL_OPTS,
    )
    op.create_index("ix_news_cat_vis_sort", "news_categories", ["is_visible", "sort_order"])

    # 10. news_assets
    op.create_table(
        "news_assets",
        _pk_col(),
        sa.Column(
            "sha256",
            sa.String(64).with_variant(mysql.CHAR(64, collation="utf8mb4_0900_bin"), "mysql"),
            nullable=False,
        ),
        sa.Column("mime", sa.String(64), nullable=False),
        sa.Column("size_bytes", UInt, nullable=False),
        sa.Column("storage_rel_path", sa.String(255), nullable=False),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("sha256", name="uk_news_assets_sha256"),
        **MYSQL_OPTS,
    )

    # 11. news_articles
    op.create_table(
        "news_articles",
        _pk_col(),
        sa.Column(
            "category_id",
            UBigInt,
            sa.ForeignKey(
                "news_categories.id",
                ondelete="RESTRICT",
                name="fk_news_articles_category_id_news_categories",
            ),
            nullable=False,
        ),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("summary", sa.String(600), nullable=False, server_default=""),
        sa.Column("body_markdown", MediumText, nullable=False),
        sa.Column(
            "cover_asset_id",
            UBigInt,
            sa.ForeignKey(
                "news_assets.id",
                ondelete="SET NULL",
                name="fk_news_articles_cover_asset_id_news_assets",
            ),
            nullable=True,
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("pinned", UTinyInt, nullable=False, server_default="0"),
        sa.Column("published_at", UTCDateTime, nullable=True),
        sa.Column(
            "author_user_id",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="SET NULL",
                name="fk_news_articles_author_user_id_users",
            ),
            nullable=True,
        ),
        sa.Column("author_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("row_version", UInt, nullable=False, server_default="1"),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        **MYSQL_OPTS,
    )
    op.create_index("ix_news_pub", "news_articles", ["status", "published_at", "id"])
    op.create_index(
        "ix_news_cat", "news_articles", ["category_id", "status", "pinned", "published_at"]
    )

    # 12. about_pages
    op.create_table(
        "about_pages",
        sa.Column("id", UTinyInt, primary_key=True, nullable=False),
        sa.Column("intro_markdown", MediumText, nullable=False),
        sa.Column("org_markdown", MediumText, nullable=False),
        sa.Column("row_version", UInt, nullable=False, server_default="1"),
        sa.Column(
            "updated_by",
            UBigInt,
            sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_about_pages_updated_by_users"),
            nullable=True,
        ),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        **MYSQL_OPTS,
    )

    # 13. manuals
    op.create_table(
        "manuals",
        sa.Column("id", bin_varchar(64), primary_key=True, nullable=False),
        sa.Column("module_code", sa.String(32), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("markdown", MediumText, nullable=False),
        sa.Column("refs", sa.Text(), nullable=False),
        sa.Column("row_version", UBigInt, nullable=False, server_default="1"),
        sa.Column(
            "updated_by",
            UBigInt,
            sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_manuals_updated_by_users"),
            nullable=True,
        ),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        **MYSQL_OPTS,
    )
    op.create_index("ix_manuals_module_code", "manuals", ["module_code"])

    # 14. manual_versions
    op.create_table(
        "manual_versions",
        _pk_col(),
        sa.Column(
            "manual_id",
            bin_varchar(64),
            sa.ForeignKey(
                "manuals.id",
                ondelete="CASCADE",
                name="fk_manual_versions_manual_id_manuals",
            ),
            nullable=False,
        ),
        sa.Column("version", UBigInt, nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("module_code", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("markdown", MediumText, nullable=False),
        sa.Column("refs", sa.Text(), nullable=False),
        sa.Column(
            "updated_by",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="SET NULL",
                name="fk_manual_versions_updated_by_users",
            ),
            nullable=True,
        ),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("manual_id", "version", name="uk_manual_ver"),
        **MYSQL_OPTS,
    )

    # 15. external_app_refs
    op.create_table(
        "external_app_refs",
        _pk_col(),
        sa.Column("platform_code", sa.String(32), nullable=False, server_default="dify"),
        sa.Column("external_id", bin_varchar(128), nullable=False),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("platform_code", "external_id", name="uk_ext_app_ref"),
        **MYSQL_OPTS,
    )

    # 16. user_favorites
    op.create_table(
        "user_favorites",
        sa.Column(
            "user_id",
            UBigInt,
            sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_user_favorites_user_id_users"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "app_ref_id",
            UBigInt,
            sa.ForeignKey(
                "external_app_refs.id",
                ondelete="CASCADE",
                name="fk_user_favorites_app_ref_id_external_app_refs",
            ),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("created_at", UTCDateTime, nullable=False),
        **MYSQL_OPTS,
    )

    # 17. notifications
    op.create_table(
        "notifications",
        _pk_col(),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column("source_event_id", sa.String(128), nullable=False),
        sa.Column(
            "recipient_user_id",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
                name="fk_notifications_recipient_user_id_users",
            ),
            nullable=False,
        ),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("object_ref", sa.String(128), nullable=True),
        sa.Column("business_status", sa.String(32), nullable=True),
        sa.Column("detail_url", sa.String(2048), nullable=True),
        sa.Column("occurred_at", UTCDateTime, nullable=False),
        sa.Column("read_at", UTCDateTime, nullable=True),
        sa.Column("retracted", UTinyInt, nullable=False, server_default="0"),
        sa.Column("created_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint(
            "source_system",
            "source_event_id",
            "recipient_user_id",
            name="uk_notif_event",
        ),
        **MYSQL_OPTS,
    )
    op.create_index(
        "ix_notif_inbox",
        "notifications",
        ["recipient_user_id", "retracted", "read_at", "occurred_at"],
    )

    # 18. audit_logs
    op.create_table(
        "audit_logs",
        _pk_col(),
        sa.Column(
            "actor_user_id",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="SET NULL",
                name="fk_audit_logs_actor_user_id_users",
            ),
            nullable=True,
        ),
        sa.Column("actor_name", sa.String(120), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("object_type", sa.String(32), nullable=True),
        sa.Column("object_id", sa.String(128), nullable=True),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("ip", sa.String(45), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", UTCDateTime, nullable=False),
        **MYSQL_OPTS,
    )
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_result", "audit_logs", ["result"])
    op.create_index("ix_audit_logs_request_id", "audit_logs", ["request_id"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])

    # 19. notification_sync_cursors
    op.create_table(
        "notification_sync_cursors",
        _pk_col(),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column(
            "user_id",
            UBigInt,
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
                name="fk_notification_sync_cursors_user_id_users",
            ),
            nullable=False,
        ),
        sa.Column("cursor", sa.String(255), nullable=False, server_default=""),
        sa.Column("updated_at", UTCDateTime, nullable=False),
        sa.UniqueConstraint("source_system", "user_id", name="uk_notif_sync_cursor"),
        **MYSQL_OPTS,
    )
    op.create_index(
        "ix_notification_sync_cursors_user_id", "notification_sync_cursors", ["user_id"]
    )

    # 20. compute_application_faq_clicks
    op.create_table(
        "compute_application_faq_clicks",
        sa.Column("question_id", sa.String(40), primary_key=True, nullable=False),
        sa.Column("click_count", UBigInt, nullable=False, server_default="0"),
        **MYSQL_OPTS,
    )


def downgrade() -> None:
    op.drop_table("compute_application_faq_clicks")
    op.drop_table("notification_sync_cursors")
    op.drop_table("audit_logs")
    op.drop_table("notifications")
    op.drop_table("user_favorites")
    op.drop_table("external_app_refs")
    op.drop_table("manual_versions")
    op.drop_table("manuals")
    op.drop_table("about_pages")
    op.drop_table("news_articles")
    op.drop_table("news_assets")
    op.drop_table("news_categories")
    op.drop_table("system_settings")
    op.drop_table("platform_features")
    op.drop_table("platforms")
    op.drop_table("user_platform_credentials")
    op.drop_table("user_auth_identities")
    op.drop_table("users")
    op.drop_table("research_groups")
    op.drop_table("departments")
