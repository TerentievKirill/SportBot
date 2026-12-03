# Olimpbet — исследование 2026-12-03

## Восстановление

Python 3 и curl (в Windows curl.exe). Зависимостей Python нет. Из этого каталога:

```powershell
py collect_olimpbet.py
py collect_olimpbet.py --catalog-only
```

Первый режим скачивает восемь словарей, каталоги пяти видов спорта, страницы расписаний пяти тестовых турниров и одну полную карточку каждого доступного турнира. --tournaments принимает список ID, --all-matches включает карточки всех обычных матчей выбранных турниров; массовая выгрузка отложена. Использовать только при разрешённом доступе, согласовать объём и условия перед массовым сбором. При любом не-200 или ошибке curl скрипт останавливается без повторов. В прежнем эксперименте /api/counters/events возвращал 403; он не используется.

Исходные данные: research_raw/olimpbet/<UTC run>/dictionaries, catalogs/<sport>/<page>.json, events/<tournament>/<page>.json, matches/<event>.json, manifest.json. Сырые ответы неизменны. Архив контрольного запуска 20261203T110229_357870Z.zip остаётся у исполнителя; не коммитим массивы сторонних данных и HAR. Словари можно восстановить тем же скриптом, но они динамические, это не гарантирует точное воспроизведение старого снимка.

## Проверенные запросы
База https://olimpbet.kz/api/; locale=ru. Все параметры и порядок query в collect_olimpbet.py. Дата scheduled-from вычисляется на момент запуска, UTC+05:00.

- GET sports, countries, markets, outcome-categories, market-categories, market-groups, virtual-categories, match-phases.
- GET v2/tournaments: sport-ids, scheduled-from, event-liveliness=false, event-statuses, event-kinds GENERAL/OUTRIGHTS, page-size=200. Следующая страница: paginationKey -> page-key. Конец: null.
- GET v2/events: tournament-ids, statuses, live=false, scheduled-from, has-line-outcomes=true, kinds GENERAL/OUTRIGHTS, page-size=20. Следующая страница: paginationKeyForward -> page-key, page-key-direction=FORWARD. Конец: null. linkedTournaments содержит связь с долгосрочными турнирами. Main: kind GENERAL, baseEventId null, eventType.code Main.
- GET events/{id}?locale=ru&with-linked-events=true: полная карточка и linkedEvents. У каждого объекта свой ID и probabilities.markets.
- GET events/{id}/probabilities?locale=ru: отдельно проверен на матче 9432058, 1670 исходов совпали с карточкой по рынку, исходу, параметрам и цене. Отсутствует virtualMarketId; не используем как замену полной карточки на этапе исследования.

## Идентификаторы и словари

Виды спорта: 100 футбол, 101 теннис, 102 баскетбол, 103 хоккей, 104 волейбол. Тестовые турниры: 2 АПЛ, 952 WTA 125 Анже, 149 NBA, 131 NHL, 1145 SuperLega. Каталог включает только текущую линию по выбранным фильтрам, не исчерпывающий исторический перечень.

| Словарь | Записей 03.12.2026 | Связь |
|---|---:|---|
| sports | 147 | sportId -> id |
| countries | 267 | countryId -> id; code и shortCode не уникальны |
| markets | 1738 | marketId -> id; orderedOutcomeTypes содержит 4093 уникальных outcomeTypeId |
| outcome-categories | 982 | categoryId -> id |
| market-categories | 2765 | UUID категории и orderedMarkets, sportIds, параметры |
| market-groups | 22 | категории и categoryMarketIds |
| virtual-categories | 2765 | orderedVirtualMarkets[].id -> probability.virtualMarketId; filteredBy.marketId, параметры и описания |
| match-phases | 139 | id, code, sportIds |

Каждый исход: event ID + marketId + outcomeTypeId + все типизированные parameters (порядок параметров не значим). Хранить исходный virtualMarketId, originalCategoryId, tradingStatus, suspended, odd. Ключ требует проверки дубликатов в конкретном снимке, не утверждаем глобальную уникальность. Не смешивать исходы связанных событий с основными рынками: одинаковый marketId на событиях голов и угловых имеет разный смысл. Сохранять baseEventId и eventType. Непустой virtualMarketId связывать со словарём виртуальных рынков, null допустим. Названия с шаблонами не заменяют правила рынка; учитывать параметры, вид спорта и время расчёта.

Подтверждённые примеры: market 1000 MATCH_WINNER_X3 (1000 П1, 1001 ничья, 1002 П2); 1003 TOTAL (1006 меньше, 1007 больше); 1004 HANDICAP (1008 первая, 1009 вторая команда); 1012 DOUBLE_CHANCE (1037 1X, 1038 12, 1039 X2). Сопоставление с другими БК ещё не выполнено.

Матч: competitors[].id/name, homeCompetitorIds определяет хозяев, порядок списка не считать гарантией. В теннисе type TEAM встречается у одиночных игроков. Внешний sr:match ID из integrations полезен для межисточникового сопоставления, не обязательный для всей линии.

## Реальный запуск

Архив 20261203T110229_357870Z.zip, 25 HTTP 200, complete_run=true. 596 записей каталога (451 GENERAL, 145 OUTRIGHTS), 44 обычных матча в пяти тестовых турнирах, пять полных карточек и 29 связанных событий. Всего 5568 исходов.

| Спорт | Каталог GENERAL/OUTRIGHTS | Матчей | Карточка ID | Основные + связанные исходы |
|---|---|---:|---:|---:|
| 100 | 251/98 | 21 | 9370807 | 3197+406 |
| 101 | 48/8 | 3 | 9451273 | 111+0 |
| 102 | 74/19 | 3 | 9458862 | 564+55 |
| 103 | 49/17 | 16 | 9453902 | 1000+89 |
| 104 | 29/3 | 1 | 9451101 | 146+0 |

В manifest ни одного несовпадения outcomesCount, неизвестного рынка/исхода или неизвестного непустого virtualMarketId. Важно: complete_run означает завершение загрузки, не автоматическую гарантию качества; проверять cards[].checks. Текущий audit не проверяет уникальность исходов и принадлежность virtualMarketId к конкретному marketId, эти дополнительные проверки выполнялись при исследовании. Один матч на спорт не доказывает все возможные форматы.

## Отложено
Полная выборка всех чемпионатов ТЗ, стабильность повторных выгрузок, допустимые лимиты и права использования данных. Исторические результаты/статистика обнаружены в JS, но не подтверждены сетевыми запросами. БД и международные API не трогаем. Следующий источник Winline.
