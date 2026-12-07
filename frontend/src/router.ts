import { createRouter, createWebHashHistory } from 'vue-router';
import ConsolePage from './pages/ConsolePage.vue';
import SettingsPage from './pages/SettingsPage.vue';
import RunDiagnosticsPage from './pages/RunDiagnosticsPage.vue';
import RunDetailPage from './pages/RunDetailPage.vue';
import ProjectPage from './pages/ProjectPage.vue';

const router = createRouter({
  // Tauri 自定义协议下非入口路径刷新不可靠，统一使用 hash 路由
  history: createWebHashHistory(),
  routes: [
    {
      path: '/',
      name: 'home',
      component: { template: '<div class="route-placeholder"></div>' },
    },
    {
      path: '/teams/:teamId/rooms/:roomId?',
      name: 'console',
      component: ConsolePage,
    },
    {
      path: '/teams/:teamId/detail',
      name: 'team-detail',
      redirect: (to) => ({
        name: 'settings',
        params: { teamId: to.params.teamId, section: 'teams' },
        query: { detailTeamId: String(to.params.teamId ?? '') },
      }),
    },
    {
      path: '/teams/:teamId/settings/:section?',
      name: 'settings',
      component: SettingsPage,
    },
    {
      // 运行诊断列表：不依赖具体团队，团队重定向 watch 对其豁免
      path: '/diagnostics/runs',
      name: 'run-diagnostics',
      component: RunDiagnosticsPage,
    },
    {
      // 运行诊断详情：runId 由页面自行加载，无需团队上下文
      path: '/diagnostics/runs/:runId',
      name: 'run-diagnostics-detail',
      component: RunDetailPage,
    },
    {
      // 项目页：不依赖团队上下文，团队重定向 watch 已对 run-diagnostics* 以外路由保持原行为，
      // 这里用独立前缀 /projects，同样不需要选团队。
      path: '/projects',
      name: 'projects',
      component: ProjectPage,
    },
  ],
});

export default router;
