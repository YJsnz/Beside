import { ACCENT, INK, MUTED, TINT } from '../design/Design';
import { messageAccessOptions, MessageAccessOption } from './MessageAccessState';

@Component
export struct ExternalMessageAccess {
  private options: MessageAccessOption[] = messageAccessOptions();

  build() {
    Column({ space: 12 }) {
      Text('外部消息防护').fontSize(20).fontWeight(FontWeight.Bold).fontColor(INK)
      Text('社交账号和短信需要分别取得平台接入与用户授权。当前版本不会读取外部消息。')
        .fontSize(14).fontColor(MUTED)
      ForEach(this.options, (option: MessageAccessOption) => {
        Column({ space: 6 }) {
          Row({ space: 8 }) {
            Text(option.label).fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK)
            Text('暂不可用').fontSize(12).fontColor(ACCENT).padding(5).backgroundColor(TINT).borderRadius(8)
          }
          Text(option.reason).fontSize(14).fontColor(MUTED)
        }.width('100%').padding(12).alignItems(HorizontalAlign.Start).backgroundColor(Color.White).borderRadius(14)
      }, (option: MessageAccessOption) => option.kind)
      Text('风险提示与实际拦截需分别验证。当前不会申请短信权限或开启监测。')
        .fontSize(13).fontColor(MUTED)
    }.width('100%').alignItems(HorizontalAlign.Start)
  }
}
