"""
Заметка по задаче «валидация листа "зп в час"».
(рабочий черновик — после реализации удалить или перенести выводы в README)

## Разбор формулировки Крис («ON CONFLICT по хэшу ставки»)

Хэш в staging (row_hash) защищает staging от повторной загрузки.
В rates хэша нет и не нужно: там роль «конфликта» играет
unique_employee_rate_period (EXCLUDE gist) — уже в 0001/0002.
Промоуть ставки повтороно безопасно: в _promote_rates уже есть
NOT EXISTS на (employee_id, valid_from = :report_period).

## Твои 4 кейса, которые должна ловить твоя валидация зп-листа

1. raw_salary = ""            -> is_valid=false,
   error_msg='salary: пусто (заполнить в справочнике)'  (уже есть у тебя)
2. raw_salary = "abc" / "3,5,7" -> 'salary: не число'
3. raw_salary = "-3" / "0"       -> 'salary: <= 0'
4. norm-расчёт: есть raw_hourly_cost > 0 -> norm_hours = salary/hourly
   (проверить, что не 0 и не NaN; =168 дефолт уже в _promote_rates — свериться!)

## Промо-прогон для самопроверки (после валидации)

    docker compose exec app python -m app.validate 3 rates
    docker compose exec app python -m app.importer promote --batch 3 --period 2026-12-01

Ожидаем: loaded = число валидных ставок; повторный promote: loaded=0, closed=0
(NOT EXISTS сработал); закрытая предыдущая ставка: для valid_from=2026-11
ставка закроется на 2026-10-31 (valid_to < valid_from нового периода).

Проверка: docker compose exec db psql -U app -d jira_analytics -c \\
  "SELECT employee_id, monthly_salary, valid_from, valid_to FROM rates ORDER BY id"

## Стык с CRUD API (Крис, это к её вчерашнему сообщению)

set_rate в API должна закрывать старую ставку тем же правилом
valid_to = valid_from - 1 — иначе API и импорт будут оставлять
разные «хвосты» истории. Сверяйте формулу, это одна строка SQL.

"""
