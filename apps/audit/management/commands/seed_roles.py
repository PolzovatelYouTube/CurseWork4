from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand
ROLE_PERMISSIONS = {
    "Администратор": ["add_user", "change_user", "delete_user", "view_user", "view_auditevent", "export_audit"],
    "Data Steward": ["view_datasource", "view_importbatch", "add_importbatch", "run_import", "view_sourcerecord", "view_qualityissue", "change_qualityissue", "view_goldensupplier", "add_goldensupplier", "change_goldensupplier", "merge_golden_supplier", "verify_golden_supplier", "view_mergecandidate", "change_mergecandidate"],
    "Владелец данных": ["view_datasource", "add_importbatch", "view_importbatch", "run_import", "view_sourcerecord", "view_own_sourcerecord", "view_ecologysnapshot"],
    "Аудитор": ["view_auditevent", "export_audit", "view_ecologysnapshot", "view_importbatch", "view_goldensupplier"],
}
ROLE_PERMISSIONS["Администратор"] += ["view_group", "add_group", "change_group", "view_datasource", "add_datasource", "change_datasource", "view_importbatch", "view_sourcerecord", "view_goldensupplier", "add_goldensupplier", "change_goldensupplier", "view_goldensupplierversion", "view_mergecandidate", "view_ecologysnapshot", "view_qualityissue"]
ROLE_PERMISSIONS["Data Steward"] += ["add_datasource", "change_datasource", "view_ecologysnapshot", "view_goldensupplierversion"]
ROLE_PERMISSIONS["Владелец данных"] += ["add_datasource", "change_datasource"]
ROLE_PERMISSIONS["Аудитор"] += ["view_datasource", "view_sourcerecord", "view_goldensupplierversion", "view_qualityissue"]
for role in ("Администратор", "Data Steward", "Аудитор"):
    ROLE_PERMISSIONS[role] += ["view_metricconfiguration", "view_fileasset"]
    ROLE_PERMISSIONS[role] += ["view_retentionrule", "view_archiveaction"]
    ROLE_PERMISSIONS[role] += ["view_deletionrequest"]
ROLE_PERMISSIONS["Администратор"] += ["view_storagejob"]
class Command(BaseCommand):
    help = "Создаёт проектные роли и назначает им разрешения"
    def handle(self, *args, **options):
        for name, codenames in ROLE_PERMISSIONS.items():
            group, _ = Group.objects.get_or_create(name=name)
            group.permissions.set(Permission.objects.filter(codename__in=codenames))
            self.stdout.write(self.style.SUCCESS(f"Роль готова: {name}"))
