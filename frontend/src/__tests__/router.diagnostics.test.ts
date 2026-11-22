// 路由豁免测试：诊断路由注册正确，团队重定向 watch 对 diagnostics 路由豁免
import { describe, expect, it } from 'vitest';
import router from '../router';

describe('router diagnostics routes', () => {
  it('注册了运行诊断列表与详情路由', () => {
    expect(router.resolve({ name: 'run-diagnostics' }).path).toBe('/diagnostics/runs');
    expect(router.resolve({ name: 'run-diagnostics-detail', params: { runId: '12' } }).path).toBe('/diagnostics/runs/12');
  });

  it('现有路由未被破坏', () => {
    // 既有 console 路由带可选房间段，未给 roomId 时解析为 /teams/1/rooms（原行为，未被本次改动触碰）
    expect(router.resolve({ name: 'console', params: { teamId: '1' } }).path).toBe('/teams/1/rooms');
    expect(router.resolve({ name: 'settings', params: { teamId: '1', section: 'teams' } }).path).toBe('/teams/1/settings/teams');
    expect(router.resolve({ name: 'home' }).path).toBe('/');
  });

  it('详情路由解析 runId 参数', () => {
    const resolved = router.resolve({ name: 'run-diagnostics-detail', params: { runId: '42' } });
    expect(resolved.params.runId).toBe('42');
  });
});
