# OJ 刷题主页

Flask 和 SQLite 构建的个人刷题主页。支持本站注册登录、保存多个 OJ 账号、汇总 Codeforces 与洛谷的刷题数据，以及查看 AtCoder 的公开统计。

**想看看我的网站？** [打开 OJ 刷题主页](https://120.26.91.98/cf-analyzer/)。

## 本地运行

需要 Python 3.11 或更新版本。

```shell
python -m pip install -r requirements.txt
python update_luogu_tags.py luogu-tags.json
python app.py
```

打开 `http://127.0.0.1:5000`。洛谷标签索引用于算法分布和推荐，可以重复运行更新命令。数据库默认保存在 `instance/accounts.sqlite3`。

## 部署

使用 WSGI 服务器加载 `app:app`，通过可信反向代理提供 HTTPS，配置持久的随机 `CF_SECRET_KEY` 和应用可写的 `CF_DATABASE` 路径。仅在代理覆盖客户端转发头且应用只接受可信代理流量时启用 `CF_TRUST_PROXY=1`。

如需展示打赏入口，在 `static/tips/` 放置自己的 `wechat.jpg` 和 `alipay.jpg`。
