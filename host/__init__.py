"""只读观看服务。

- :mod:`host.mime` —— 两套 MIME 策略(观看层静态文件 / 库内文件,**不得合并**);
- :mod:`host.registry` —— 合成 ``/registry.json``(每次请求重建);
- :mod:`host.server` —— ``LibraryHost``:HTTP 服务、库根白名单、按路径 CSP、Host 校验;
- :mod:`host.plugin_install` —— 游戏插件包的安装与移除,是本包唯一会写盘的模块。

除 :mod:`host.plugin_install` 外,本包只读文件、不联网,只暴露 ``viewer/`` 静态文件、
库根白名单与合成文档。
"""
