# 让 pytest 把 server/ 加入 sys.path，tests 里 `from app.main import ...` 才能导入
# （CI 直接跑 pytest 二进制时 cwd 不在 sys.path，本地 python -m pytest 则在）
