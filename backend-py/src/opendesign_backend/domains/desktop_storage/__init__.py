"""桌面存储域。

壳内不写业务逻辑：这里承担用量/校验/快照/复制/清理/指针与品牌迁移，
壳只留 dialog、flock 编排与停开 runtime。所有用户可见文案是固定话术，不得随手改写。
"""
from .brand_migration import execute as execute_brand_migration
from .brand_migration import plan as plan_brand_migration
from .cleanup import cleanup_previous
from .location import migration_location, save, save_location, save_migration
from .migrate import MigrationCancelled, copy_closed_workspace, new_progress, validate
from .paths import LOCATION_FILE, SCRATCH_REL, canonical, free_bytes, overlaps, same_location
from .snapshot import snapshot, verify_snapshot
from .usage import inspect, with_previous

__all__ = [
    "canonical", "free_bytes", "overlaps", "same_location",
    "LOCATION_FILE", "SCRATCH_REL",
    "inspect", "with_previous", "snapshot", "verify_snapshot",
    "validate", "copy_closed_workspace", "new_progress", "MigrationCancelled",
    "migration_location", "save", "save_migration", "save_location",
    "cleanup_previous", "plan_brand_migration", "execute_brand_migration",
]