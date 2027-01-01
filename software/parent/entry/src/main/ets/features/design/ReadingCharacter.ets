import { CharacterFrame } from './CharacterFrame';

@Component
export struct ReadingCharacter {
  @Prop variant: number = 0;
  @Prop compact: boolean = false;

  build() {
    CharacterFrame({ image: this.variant === 1 ? $r('app.media.character_boy') :
      this.variant === 2 ? $r('app.media.character_family') : $r('app.media.character_girl'), compact: this.compact })
  }
}
