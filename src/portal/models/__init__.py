"""导入并导出全部 20 张 ORM 数据表模型，确保 Base.metadata 完整收集。"""

from portal.models.content import AboutPage, Manual, ManualVersion
from portal.models.news import NewsArticle, NewsAsset, NewsCategory
from portal.models.organization import Department, ResearchGroup
from portal.models.personal import (
    AuditLog,
    ComputeFaqClick,
    Notification,
    NotificationSyncCursor,
    UserFavorite,
)
from portal.models.platform import ExternalAppRef, Platform, PlatformFeature, SystemSetting
from portal.models.user import User, UserAuthIdentity, UserPlatformCredential

__all__ = [
    "Department",
    "ResearchGroup",
    "User",
    "UserAuthIdentity",
    "UserPlatformCredential",
    "Platform",
    "PlatformFeature",
    "SystemSetting",
    "NewsCategory",
    "NewsAsset",
    "NewsArticle",
    "AboutPage",
    "Manual",
    "ManualVersion",
    "ExternalAppRef",
    "UserFavorite",
    "Notification",
    "NotificationSyncCursor",
    "ComputeFaqClick",
    "AuditLog",
]
