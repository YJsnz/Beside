import { http } from '@kit.NetworkKit';
import { DemoState, validEndpoint, validate } from './DemoState';

interface ActionBody {
  action: string;
  value: string;
  taskId: string;
}

export async function requestState(base: string, token: string, action: string = '', value: string = '', taskId: string = ''): Promise<DemoState> {
  if (!validEndpoint(base) || token.trim().length === 0) { throw new Error('请配置 HTTPS 或本机联调地址及令牌'); }
  const client = http.createHttp();
  try {
    const body: ActionBody = { action: action, value: value, taskId: taskId };
    const options: http.HttpRequestOptions = {
      method: action ? http.RequestMethod.POST : http.RequestMethod.GET,
      header: { 'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json' },
      connectTimeout: 5000, readTimeout: 5000,
      extraData: action ? JSON.stringify(body) : ''
    };
    const response = await client.request(base + (action ? '/demo/action' : '/demo/state'), options);
    if (response.responseCode !== 200) { throw new Error('服务请求失败（' + response.responseCode + '）'); }
    if (typeof response.result !== 'string') { throw new Error('服务返回的数据格式无效'); }
    return validate(response.result);
  } finally { client.destroy(); }
}
