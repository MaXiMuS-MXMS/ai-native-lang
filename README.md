# ai-native-lang

Исполняемый язык для ИИ-агентов. Один агент может начать программу с пустого типизированного узла, сохранить черновик, а другой — открыть его в новом процессе, закончить и запустить. Черновик переносит цель, сигнатуру, проверочные примеры и незавершённые части. Готовая программа работает без модели.

## Запуск

Из корня репозитория выполните команды в Python 3.10 или новее. Используется стандартная библиотека.

```sh
python -m ainative protocol
python -m ainative schema --version 2
python -m ainative run examples/signal/program.json examples/signal/input.json
```

Первые две команды дают модели протокол действий и грамматику графа в JSON. Третья выполняет программу для пар измерений 6 и 4, 2 и 5. Программа суммирует квадраты разностей и возвращает 13. Команда `python -m pip install .` устанавливает также консольную команду `ainative`.

## Передача программы между моделями

В этих командах `start` создаёт пустой черновик, первый агент задаёт свёртку списка, а Gemini дописывает её тело. Для промежуточных файлов выберите свободные имена.

```sh
python -m ainative start experiments/handoff/energy/signature.json experiments/handoff/energy/contract.json > draft0.json
python -m ainative fill draft0.json experiments/handoff/energy/author-edit.json > draft1.json
python -m ainative context draft1.json result next_energy
python -m ainative fill draft1.json experiments/handoff/energy/gemini-retry.json > draft2.json
python -m ainative finish draft2.json > energy.json
python -m ainative verify energy.json experiments/handoff/energy/contract.json
```

В `context` агент видит цель, требуемый тип и доступные значения. Для другой декомпозиции `reopen` снова открывает выбранный узел. Команда `trace` показывает фактические значения внутри вычисления. [Спецификация v0.2](docs/v2.md) · [Результаты передачи программ](experiments/handoff/README.md)

Ещё один агент получил задачу на естественном языке и сам выбрал алгоритм. Его [программа по результатам забегов](examples/best-times/program.json) возвращает лучшее положительное время финиша для каждого спортсмена и ноль, если подходящих забегов нет. На входе из примера результат равен `[14, 0, 0, 9]`.

```sh
python -m ainative run examples/best-times/program.json examples/best-times/input.json
```

## Исправление программы

Следующие команды воспроизводят ошибку первого эксперимента. Для файлов `broken.json` и `fixed.json` используйте свободные имена. На шаге `verify` ожидается код завершения 1. В отчёте будет конкретный вход, для которого программа вернула 1 при ожидаемом значении 2.

```sh
python experiments/visits/replay.py --export-broken broken.json
python -m ainative verify broken.json examples/visits/contract.json
python -m ainative inspect broken.json visits
python -m ainative patch broken.json experiments/visits/graph-repair.json examples/visits/contract.json > fixed.json
python -m ainative verify fixed.json examples/visits/contract.json
```

Правка указывает узел, поле, его прежнее и новое значения. Исполнитель проверяет исходное значение, типы результирующего графа и все примеры контракта, затем выводит исправленную программу. Случаи контракта хранятся в отдельном файле.

Если одно требование затрагивает несколько узлов, агент может передать их одним пакетом. Например, при переходе с числового идентификатора на строковый нужно переключить оба операнда сравнения. Исполнитель сверяет каждое прежнее значение с исходной программой и проверяет типы и контракт у собранного результата. [Формат атомарной правки и примеры](docs/atomic.md)

## Как агент находит различие между двумя правками

Команда `witness` принимает один исходный граф, две правки, существующий контракт и конечную область входов. Если обе правки проходят контракт, команда ищет вход, на котором они ведут себя по-разному. Следующая команда воспроизводит поиск на программе учёта личных рекордов.

```sh
python experiments/witness/best_times.py
```

Четыре исходных примера допускают две трактовки незавершённой попытки. В одной версии предыдущий рекорд сохраняется, в другой сбрасывается до нуля. По найденному входу агент может запросить решение владельца правила или вычислить ожидаемый ответ по независимой спецификации. [Формат вызова и гарантии](docs/witness.md) · [Сравнение способов поиска](experiments/witness/README.md)

## Проверки и эксперимент

Инструменты 0.3.0 позволяют агенту читать цепочку зависимостей ограниченными порциями. Команда `python -m ainative slice examples/signal/program.json squares square --depth 2 --limit 3` показывает до трёх определений и возвращает ID на границе среза для следующего запроса. В [опыте на двух программах по 161 узлу](experiments/locality/README.md) агентам хватило такого доступа, чтобы исправить обе ошибки. Полный режим и контроль на Python прошли те же скрытые проверки.

В [сравнении с Python](experiments/repair/README.md) четыре изолированные сессии модели искали ошибку в незнакомой программе. На обоих языках первые правки решили все шесть задач и прошли 773 скрытых входа. Для чтения вложенного узла и его соседей в готовом графе доступна команда `python -m ainative inspect examples/signal/program.json squares --local`.

```sh
python -m unittest discover -s tests -v
python experiments/visits/replay.py
python experiments/handoff/replay.py
python experiments/repair/replay.py
python experiments/locality/replay.py
python experiments/witness/replay.py --check experiments/witness/results.json
python experiments/atomic/replay.py --check experiments/atomic/results.json
python experiments/atomic/identity/replay.py
```

В пилоте один агент написал эквивалентные программы для графа и Python. В обе внесли один и тот же дефект, затем два других агента независимо получили по одной попытке его исправить. Условия, ответы и границы выводов описаны в [протоколе эксперимента](experiments/visits/README.md).

Версия v0.1 выполняет конечные графы чистых операций с числами, логическими значениями, строками, списками и записями. Форматы программы, контракта, правки и диагностики описаны в [спецификации языка](docs/language.md).

В [заметках по проектированию](docs/design-notes.md) зафиксированы исходные сценарии для версий правил, нормализации графа и внешних действий.
