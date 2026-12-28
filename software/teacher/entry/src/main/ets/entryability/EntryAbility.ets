import { UIAbility } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';
export default class EntryAbility extends UIAbility {
  onForeground(): void {
    AppStorage.setOrCreate('besideForeground', true);
  }
  onBackground(): void {
    AppStorage.setOrCreate('besideForeground', false);
  }
  onWindowStageCreate(stage: window.WindowStage): void {
    stage.loadContent('pages/Index');
  }
}
