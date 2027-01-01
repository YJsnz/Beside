import { CharacterFrame } from './CharacterFrame';

@Component
export struct ReadingCharacter {
  @Prop variant: number = 0;
  @Prop compact: boolean = false;

  build() {
    CharacterFrame({ image: this.variant === 1 ? $r('app.media.character_boy') : $r('app.media.character_teacher'),
      compact: this.compact })
  }
}
