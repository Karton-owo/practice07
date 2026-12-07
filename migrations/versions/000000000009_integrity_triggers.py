"""0009: триггеры целостности (индивидуальное задание)

Revision ID: 000000000009
Revises: 000000000008
Create Date: 2026-12-07

Триггеры нужны там, где CHECK/FK не хватает: правило зависит от других строк
или от другой таблицы. Логика живёт в БД, поэтому её нельзя обойти через psql,
будущий API или ручную правку — не только через наш Python.

1. trg_allocation_weights_sum (allocation_rules)
   Сумма весов по одному general_project_id обязана быть ровно 1 (0 — если
   правил нет). Это CONSTRAINT TRIGGER DEFERRABLE INITIALLY DEFERRED:
   проверка происходит на COMMIT. Иначе нельзя было бы вставить 60% и 40%
   двумя отдельными INSERT — после первого сумма 0.6 и сразу исключение.
   При UPDATE, меняющем general_project_id, проверяются и старый, и новый.

2. trg_rates_close_previous (rates)
   SCD-2: новая ОТКРЫТАЯ ставка закрывает предыдущую открытую ставку того же
   сотрудника за день до valid_from. UPDATE старой строки выполняется в
   BEFORE INSERT, то есть до проверки EXCLUDE: к моменту вставки интервалы
   уже не пересекаются. Если новая ставка вставляется раньше открытой —
   понятная ошибка 23P01, а не сырой exclusion violation.
   Ставки с явным valid_to (исторические) не трогаем: их проверяет EXCLUDE.

3. trg_absence_working_day (absences)
   Отсутствие можно оформить только на рабочий день по production_calendar.
   Отпуск в субботу — ошибка данных, а не «ноль часов»; день вне календаря —
   тоже отказ, иначе норму не из чего вычитать.
   ВАЖНО для API: POST /absences должен пропускать выходные при раскрытии
   диапазона date_from..date_to, иначе триггер вернёт 23514.

Существующие данные проверяются до создания триггеров: миграция не должна
делать вид, что всё хорошо, если в БД уже есть битые строки.
"""

from alembic import op

revision = "000000000009"
down_revision = "000000000008"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
-- ---------------------------------------------------------------------------
-- 0. Проверка уже существующих данных (на чистой БД — no-op).
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT general_project_id,
               sum(weight_coefficient) AS weight_sum
        FROM allocation_rules
        GROUP BY general_project_id
        HAVING sum(weight_coefficient) <> 1
    LOOP
        RAISE EXCEPTION
            'allocation_rules: general_project_id=% имеет сумму весов % (нужна 1)',
            r.general_project_id, r.weight_sum;
    END LOOP;
END $$;

DO $$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT a.id, a.absence_date
        FROM absences a
        LEFT JOIN production_calendar c ON c.calendar_date = a.absence_date
        WHERE c.calendar_date IS NULL OR NOT c.is_working_day
        ORDER BY a.id
    LOOP
        RAISE EXCEPTION
            'absences.id=%: дата % нерабочая или отсутствует в production_calendar',
            r.id, r.absence_date;
    END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- 1. Сумма весов аллокации = 1 (deferred constraint trigger).
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_allocation_weights_sum() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_general_id integer;
    v_sum        numeric;
    v_cnt        integer;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_general_id := OLD.general_project_id;
    ELSE
        v_general_id := NEW.general_project_id;
    END IF;

    SELECT COALESCE(sum(weight_coefficient), 0), count(*)
      INTO v_sum, v_cnt
      FROM allocation_rules
     WHERE general_project_id = v_general_id;

    IF v_cnt > 0 AND v_sum <> 1 THEN
        RAISE EXCEPTION
            'Сумма weight_coefficient для general_project_id=% равна %, должна быть 1',
            v_general_id, v_sum
            USING ERRCODE = '23514',
                  HINT = 'Сумма весов по одному общему проекту обязана быть ровно 1';
    END IF;

    -- При переносе правила из одного общего проекта в другой проверяем и старый.
    IF TG_OP = 'UPDATE'
       AND OLD.general_project_id IS DISTINCT FROM NEW.general_project_id THEN
        v_general_id := OLD.general_project_id;

        SELECT COALESCE(sum(weight_coefficient), 0), count(*)
          INTO v_sum, v_cnt
          FROM allocation_rules
         WHERE general_project_id = v_general_id;

        IF v_cnt > 0 AND v_sum <> 1 THEN
            RAISE EXCEPTION
                'Сумма weight_coefficient для general_project_id=% равна %, должна быть 1',
                v_general_id, v_sum
                USING ERRCODE = '23514',
                      HINT = 'После переноса правила старый общий проект должен сохранить сумму весов 1';
        END IF;
    END IF;

    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_allocation_weights_sum ON allocation_rules;
CREATE CONSTRAINT TRIGGER trg_allocation_weights_sum
AFTER INSERT OR UPDATE OR DELETE ON allocation_rules
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION fn_allocation_weights_sum();

-- ---------------------------------------------------------------------------
-- 2. Ставки: закрыть предыдущую открытую ставку до вставки новой.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_rates_close_previous() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_prev_id   integer;
    v_next_from date;
BEGIN
    -- Историческую закрытую ставку не трогаем: её пересечения ловит EXCLUDE.
    IF NEW.valid_to IS NULL THEN
        SELECT id
          INTO v_prev_id
          FROM rates
         WHERE employee_id = NEW.employee_id
           AND valid_to IS NULL
           AND valid_from < NEW.valid_from
         ORDER BY valid_from DESC
         LIMIT 1;

        IF v_prev_id IS NOT NULL THEN
            UPDATE rates
               SET valid_to = NEW.valid_from - 1
             WHERE id = v_prev_id;
        END IF;

        -- Открытая ставка с valid_from >= новой — это разрыв истории назад.
        SELECT min(valid_from)
          INTO v_next_from
          FROM rates
         WHERE employee_id = NEW.employee_id
           AND valid_to IS NULL
           AND valid_from >= NEW.valid_from;

        IF v_next_from IS NOT NULL THEN
            RAISE EXCEPTION
                'У сотрудника % уже есть открытая ставка с %: нельзя открыть новую с %',
                NEW.employee_id, v_next_from, NEW.valid_from
                USING ERRCODE = '23P01',
                      HINT = 'Сначала закройте или скорректируйте будущую ставку';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_rates_close_previous ON rates;
CREATE TRIGGER trg_rates_close_previous
BEFORE INSERT ON rates
FOR EACH ROW EXECUTE FUNCTION fn_rates_close_previous();

-- ---------------------------------------------------------------------------
-- 3. Отсутствия: только рабочие дни производственного календаря.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_absence_working_day() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_is_working boolean;
BEGIN
    SELECT is_working_day
      INTO v_is_working
      FROM production_calendar
     WHERE calendar_date = NEW.absence_date;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'Дата % отсутствует в production_calendar', NEW.absence_date
            USING ERRCODE = '23514',
                  HINT = 'Расширьте производственный календарь перед внесением отсутствия';
    END IF;

    IF NOT v_is_working THEN
        RAISE EXCEPTION
            'Нельзя оформить отсутствие на нерабочий день %', NEW.absence_date
            USING ERRCODE = '23514',
                  HINT = 'Отсутствия вносятся только на рабочие дни по производственному календарю';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_absence_working_day ON absences;
CREATE TRIGGER trg_absence_working_day
BEFORE INSERT OR UPDATE ON absences
FOR EACH ROW EXECUTE FUNCTION fn_absence_working_day();
"""


DOWNGRADE_SQL = """
DROP TRIGGER IF EXISTS trg_absence_working_day ON absences;
DROP TRIGGER IF EXISTS trg_rates_close_previous ON rates;
DROP TRIGGER IF EXISTS trg_allocation_weights_sum ON allocation_rules;

DROP FUNCTION IF EXISTS fn_absence_working_day();
DROP FUNCTION IF EXISTS fn_rates_close_previous();
DROP FUNCTION IF EXISTS fn_allocation_weights_sum();
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
