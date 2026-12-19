// Agent军团工作台 PC 壳：只加载 web/ 前端构建产物，业务状态全在 NAS 容器后端。
// 后端地址由前端存 localStorage.server_url，首次启动在登录页填写。
#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running Agent军团工作台");
}
