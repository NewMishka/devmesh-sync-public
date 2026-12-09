"""Pure, testable UI state decisions; independent from Qt and the sync engine."""
from dataclasses import dataclass


@dataclass(frozen=True)
class HomeState:
    page: str
    action: str
    primary: str
    empty_title: str
    empty_description: str
    hint: str


def home_state(cfg):
    """Never present a Sync button until configuration includes projects."""
    if not cfg:
        return HomeState('welcome', 'setup', 'Настроить',
                         'Подключите хранилище и проекты',
                         'DevMesh Sync хранит копии на Keenetic, а Codex, Claude и другие '
                         'инструменты продолжают работать с файлами на вашем компьютере.',
                         '1. Настройте WebDAV    →    2. Добавьте проекты    →    3. Проверьте синхронизацию')
    if not cfg.get('projects'):
        return HomeState('welcome', 'add-project', 'Добавить проект',
                         'Добавьте свой первый проект',
                         'Подключение сохранено. Добавьте локальный проект или выберите готовые проекты с SSD в мастере настройки.',
                         '1. Выберите проекты    →    2. Укажите папки на компьютере    →    3. Выполните первый запуск')
    return HomeState('projects', 'sync', 'Синхронизировать всё', '', '', '')


def connection_state(configured, verified):
    """Badge (label, foreground, background), never treating configured as connected."""
    if not configured:
        return ('●  Нет настроек', '#7A5C2C', '#FFF4DF')
    if verified is True:
        return ('●  WebDAV доступен', '#16705C', '#E4F7EE')
    if verified is False:
        return ('●  WebDAV недоступен', '#A43D42', '#FDEDED')
    return ('●  WebDAV не проверен', '#566B85', '#EDF2F9')
