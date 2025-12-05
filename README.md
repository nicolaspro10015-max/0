# Обновления и запуск

1. Установите зависимости:
   pip install -r requirements.txt
   (добавьте: flask, prometheus_client, requests, redis, plotly, seaborn, matplotlib если нужно)

2. Создайте/обновите БД:
   python -c "from historical_db import create_db; create_db()"

3. (Опционально) Выполните миграцию индексов:
   sqlite3 dota_hist.db < migrate_indices.sql
   или запустите migrate_db.py если есть.

4. Запустите health endpoint:
   python health_check.py

5. Для массового обновления с параллельным импортом:
   from historical_db import update_db_with_matches_parallel
   update_db_with_matches_parallel([list_of_match_ids], max_workers=4)

6. Соберите артефакты:
   python aggregate_stats.py

7. Для перекодировки файлов в UTF-8:
   python reencode_py_to_utf8.py --dry-run
   python reencode_py_to_utf8.py