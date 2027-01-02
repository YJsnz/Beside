export class MessageAccessOption {
  kind: string = '';
  label: string = '';
  reason: string = '';
}

/** No external message provider is installed in this release. */
export function messageAccessOptions(): MessageAccessOption[] {
  const social = new MessageAccessOption();
  social.kind = 'social';
  social.label = '社交账号';
  social.reason = '尚未接入获授权的社交平台接口，无法绑定或获取聊天内容。';
  const sms = new MessageAccessOption();
  sms.kind = 'sms';
  sms.label = '短信';
  sms.reason = '尚未取得系统短信访问权限并接入短信接口，无法读取短信。';
  return [social, sms];
}
