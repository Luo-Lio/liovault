"""采集流水线使用的异常类型。"""


class AssetVersionDriftError(RuntimeError):
    """下载清单的资源版本与当前激活代际不同。"""


class ExportIncomplete(RuntimeError):
    """至少一个可导出条目导出失败，事务不得激活。"""


class CorruptGenerationError(RuntimeError):
    """同版本合并前发现当前代际物理内容或依赖闭包损坏。"""


class DuplicateKeys(RuntimeError):
    """组装后的索引里出现同 key 的重复条目，事务不得激活。"""


class Cancelled(RuntimeError):
    """采集被协作式取消：调用方在检查点请求取消，本次事务整体放弃。

    取消是**协作式**的：流水线只在检查点轮询 ``should_cancel()``，命中即让统一
    收尾路径 ``writer.abort()``（只清暂存）后抛本异常 —— **不产生新代际、不动旧
    代际与指针**，也不依赖任何"杀线程"机制（runner 必须自己轮询并收尾）。
    """
