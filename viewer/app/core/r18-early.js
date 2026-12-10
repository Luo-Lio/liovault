/**
 * 在首屏绘制前应用 R18 遮罩状态。
 *
 * 这是普通脚本，必须放在各页 `<head>` 里、样式表之前执行：游戏页的角色剧情
 * 封面是首屏列表的一部分，等模块脚本跑起来再挂 `data-r18` 会先闪一下原图。
 * 主页设置写入 `cg-r18`，这里只读，不写回。键名与 `content-mask.js` 保持一致。
 */
(function () {
  var KEY = 'cg-r18'

  function apply(raw) {
    var masked = raw !== 'shown'
    document.documentElement.setAttribute('data-r18', masked ? 'masked' : 'shown')
  }

  try {
    apply(window.localStorage.getItem(KEY))
  } catch (error) {
    // 隐私模式下存储不可用：按默认遮罩处理，宁可多遮一层也不露原图。
    apply(null)
  }

  // 同一浏览器里另一个标签页改了开关时，本页跟着变，不用刷新。
  window.addEventListener('storage', function (event) {
    if (event.key !== KEY && event.key !== null) return
    try {
      apply(window.localStorage.getItem(KEY))
    } catch (error) {
      apply(null)
    }
  })
})()
